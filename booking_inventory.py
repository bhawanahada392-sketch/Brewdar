"""Kota booking times are local wall times. All writers lock the café first."""
from datetime import datetime, timedelta, timezone

import click
from flask import abort
from flask.cli import with_appcontext
from sqlalchemy import or_

from models import ActivityLog, Booking, BookingMinute, Cafe, CafeTable, db


class Unavailable(Exception):
    """A request should remain pending without changing the owner's note."""


def now():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)


def lock_cafe(cafe_id):
    # Use a current locking read even if authentication already opened a MySQL snapshot.
    return db.session.scalar(db.select(Cafe).where(Cafe.id == cafe_id)
                             .execution_options(populate_existing=True, booking_lock=True)
                             .with_for_update())


def lock_booking(booking_id):
    cafe_id = db.session.scalar(db.select(Booking.cafe_id).where(Booking.id == booking_id))
    if cafe_id is None:
        abort(404)
    cafe = lock_cafe(cafe_id)
    booking = db.session.get(Booking, booking_id, with_for_update=True, populate_existing=True)
    if not cafe or not booking or booking.cafe_id != cafe.id:
        abort(404)
    return cafe, booking


def within_hours(start, minutes, hours):
    """Simple ranges only. Allow the end exactly at closing, including overnight."""
    if not hours:
        return True
    minute = start.hour * 60 + start.minute
    for opening, closing in hours:
        if closing <= opening:
            closing += 1440
        for candidate in (minute, minute + 1440):
            if opening <= candidate < closing and (minutes is None or candidate + minutes <= closing):
                return True
    return False


def allocate(cafe, booking, hours):
    """Caller holds café and booking locks through notification and commit."""
    start = booking.starts_at
    if start <= now() or start.second or start.microsecond:
        raise Unavailable("This request needs a new future time in whole minutes.")
    duration = cafe.booking_minutes
    tables = db.session.scalars(db.select(CafeTable).where(CafeTable.cafe_id == cafe.id)
                                .order_by(CafeTable.seats, CafeTable.number).with_for_update()).all()
    if not duration or not tables:
        raise Unavailable("Request only. Set up tables and a visit duration before confirming.")
    try:
        end = start + timedelta(minutes=duration)
    except OverflowError:
        raise Unavailable("Choose an earlier date for this visit.") from None
    if not within_hours(start, duration, hours):
        raise Unavailable("The full visit must fit within the cafe’s opening hours.")
    legacy = db.session.scalar(db.select(Booking.id).filter_by(cafe_id=cafe.id, status="confirmed")
                               .where(or_(Booking.table_number.is_(None), Booking.duration_minutes.is_(None)))
                               .limit(1).with_for_update())
    if legacy is not None:
        raise Unavailable("Resolve earlier confirmations without a table or duration first.")
    if booking.party_size > tables[-1].seats:
        raise Unavailable("No configured table seats this group. The request is still pending.")
    for table in tables:
        if table.seats < booking.party_size:
            continue
        taken = db.session.scalar(db.select(BookingMinute.booking_id)
                                  .filter_by(cafe_id=cafe.id, table_number=table.number)
                                  .where(BookingMinute.starts_at >= start, BookingMinute.starts_at < end)
                                  .limit(1).with_for_update())
        if taken is not None:
            continue
        booking.table_number = table.number
        booking.duration_minutes = duration
        db.session.flush()
        # The composite primary key is the final exclusion guard, even if two
        # writers ever select the same table. All minutes commit or roll back together.
        db.session.execute(BookingMinute.__table__.insert(), [
            dict(cafe_id=cafe.id, table_number=table.number, booking_id=booking.id,
                 starts_at=start + timedelta(minutes=i)) for i in range(duration)
        ])
        return
    raise Unavailable("No suitable table is free for the full visit. This request is still pending.")


def release(booking):
    db.session.execute(db.delete(BookingMinute).where(BookingMinute.booking_id == booking.id))


@click.command("configure-booking")
@click.option("--cafe-id", type=click.IntRange(min=1), required=True)
@click.option("--minutes", type=click.IntRange(1, 1440))
@click.option("--seats", multiple=True, type=click.IntRange(1, 2147483647),
              help="Repeat once per bookable table, in table number order.")
@click.option("--request-only", is_flag=True, help="Retire inventory after all reservations end.")
@with_appcontext
def configure_booking(cafe_id, minutes, seats, request_only):
    """Replace a café's explicit table inventory. Never infer capacity from listings."""
    if (request_only and (minutes or seats)) or (not request_only and (not minutes or not seats)):
        raise click.UsageError("Provide --minutes and --seats together, or only --request-only.")
    cafe = lock_cafe(cafe_id)
    if cafe is None:
        raise click.ClickException("Unknown café.")
    confirmed = db.session.scalars(db.select(Booking).filter_by(cafe_id=cafe.id, status="confirmed")
                                   .with_for_update()).all()
    stamp = now()
    if any(not b.ends_at or not b.table_number or b.ends_at > stamp for b in confirmed):
        raise click.ClickException("Resolve active and legacy confirmations before changing inventory.")
    old = db.session.scalars(db.select(CafeTable.seats).filter_by(cafe_id=cafe.id)
                             .order_by(CafeTable.number).with_for_update()).all()
    db.session.add(ActivityLog(action="configure_booking", entity_type="cafe", entity_id=cafe_id,
                               details={"source": "flask_cli", "before": [cafe.booking_minutes, old],
                                        "after": [minutes, list(seats)]}))
    db.session.execute(db.delete(BookingMinute).where(BookingMinute.cafe_id == cafe_id,
                                                      BookingMinute.starts_at < stamp))
    db.session.execute(db.delete(CafeTable).where(CafeTable.cafe_id == cafe_id))
    cafe.booking_minutes = minutes
    for number, size in enumerate(seats, 1):
        db.session.add(CafeTable(cafe_id=cafe.id, number=number, seats=size))
    db.session.commit()
    click.echo(f"{cafe.name} · " + ("request only" if request_only else f"{minutes} min, table seats {seats}"))


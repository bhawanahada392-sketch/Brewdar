"""Kota booking times are local wall times. All writers lock the café first."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import re

import click
from flask import abort
from flask.cli import with_appcontext
from sqlalchemy import or_

from models import ActivityLog, Booking, BookingBlock, BookingMinute, Cafe, CafeTable, Notification, db


CAN_REQUEST = "Can request this time"
NO_TABLE = "No matching table at this time"
UNKNOWN = "Availability not provided"


class Unavailable(Exception):
    """A request should remain pending without changing the owner's note."""


try:
    KOTA = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    # Windows can lack the IANA database. Preserve the existing IST offset there.
    KOTA = timezone(timedelta(hours=5, minutes=30), "IST")


def now():
    return datetime.now(KOTA).replace(tzinfo=None)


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


def parse_clock(value):
    """Parse browser times at minute precision, including optional zero seconds."""
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9](?::00(?:\.0{1,6})?)?", value):
        raise ValueError("Use a valid time in whole minutes.")
    return datetime.strptime(value[:5], "%H:%M").time()


def parse_wall_time(value):
    day, sep, clock = value.partition("T")
    if not sep or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise ValueError("Use a valid date and time.")
    return datetime.combine(datetime.fromisoformat(day).date(), parse_clock(clock))


def visit_input(values):
    """One complete local timestamp and party size. Empty filters leave discovery alone."""
    keys = ("date", "time", "party_size")
    if not any(values.get(k) for k in keys):
        return None
    day, clock, count = (values.get(k, "") for k in keys)
    try:
        if any(len(values.getlist(k)) != 1 for k in keys) or not re.fullmatch(r"[0-9]{1,2}", count):
            raise ValueError
        start = parse_wall_time(day + "T" + clock)
        if start <= now() or start.date() == datetime.max.date() or not 1 <= int(count) <= 20:
            raise ValueError
        return start, int(count)
    except ValueError:
        raise ValueError("Choose a future date, time in IST and a group of 1–20 guests.") from None


def clock_minutes(value):
    return value.hour * 60 + value.minute


def fits_hours(cafe, start, hours):
    if cafe.booking_from is not None:
        bounds = [(clock_minutes(cafe.booking_from), clock_minutes(cafe.booking_until))]
        if not within_hours(start, cafe.booking_minutes, bounds):
            return False
    return within_hours(start, cafe.booking_minutes, hours)


def blocked(cafe, start, *, lock=False):
    end = start + timedelta(minutes=cafe.booking_minutes or 1)
    if not lock:
        return any(b.starts_at < end and b.ends_at > start for b in cafe.booking_blocks)
    query = db.select(BookingBlock.id).where(BookingBlock.cafe_id == cafe.id,
            BookingBlock.starts_at < end, BookingBlock.ends_at > start).limit(1)
    return db.session.scalar(query.with_for_update()) is not None


def table_fits(table, party_size):
    return table.active and table.seats >= party_size


def legacy_holds():
    return db.select(Booking.cafe_id).where(Booking.status == "confirmed",
        or_(Booking.table_number.is_(None), Booking.duration_minutes.is_(None)))


def availability(cafes, visit, parse_hours):
    """Read-only snapshot. Compare each occupied table's first minute to the cafe-specific end."""
    if not visit or not cafes:
        return {}
    start, size = visit
    ids = [c.id for c in cafes]
    uncertain = set(db.session.scalars(legacy_holds().where(Booking.cafe_id.in_(ids))))
    busy = {(cid, number): first for cid, number, first in db.session.execute(
        db.select(BookingMinute.cafe_id, BookingMinute.table_number, db.func.min(BookingMinute.starts_at))
        .where(BookingMinute.cafe_id.in_(ids), BookingMinute.starts_at >= start,
               BookingMinute.starts_at < start + timedelta(days=1))
        .group_by(BookingMinute.cafe_id, BookingMinute.table_number))}
    results = {}
    for cafe in cafes:
        hours = parse_hours(cafe.display_hours)
        if (not cafe.booking_minutes or not any(t.active for t in cafe.booking_tables)
                or (not hours and cafe.booking_from is None) or cafe.id in uncertain):
            results[cafe.id] = UNKNOWN
            continue
        end = start + timedelta(minutes=cafe.booking_minutes)
        free = (fits_hours(cafe, start, hours) and not blocked(cafe, start)
                and any(table_fits(t, size) and busy.get((cafe.id, t.number), datetime.max) >= end
                        for t in cafe.booking_tables))
        results[cafe.id] = CAN_REQUEST if free else NO_TABLE
    return results


def allocate(cafe, booking, hours, *, move_to=None):
    """Caller holds cafe and booking locks until the whole transaction commits."""
    start = move_to or booking.starts_at
    if start <= now() or start.second or start.microsecond:
        raise Unavailable("This request needs a new future time in whole minutes.")
    duration = cafe.booking_minutes
    tables = db.session.scalars(db.select(CafeTable).where(CafeTable.cafe_id == cafe.id, CafeTable.active.is_(True))
                                .order_by(CafeTable.seats, CafeTable.number).with_for_update()).all()
    if not duration or not tables:
        raise Unavailable("Request only. Set up tables and a visit duration before confirming.")
    try:
        end = start + timedelta(minutes=duration)
    except OverflowError:
        raise Unavailable("Choose an earlier date for this visit.") from None
    if not fits_hours(cafe, start, hours) or blocked(cafe, start, lock=True):
        raise Unavailable("This visit falls outside bookable hours or overlaps a closure.")
    if db.session.scalar(legacy_holds().where(Booking.cafe_id == cafe.id).limit(1).with_for_update()):
        raise Unavailable("Resolve earlier confirmations without a table or duration first.")
    if booking.party_size > tables[-1].seats:
        raise Unavailable("No configured table seats this group. The request is still pending.")
    for table in tables:
        if not table_fits(table, booking.party_size):
            continue
        taken = db.session.scalar(db.select(BookingMinute.booking_id)
                                  .filter_by(cafe_id=cafe.id, table_number=table.number)
                                  .where(BookingMinute.starts_at >= start, BookingMinute.starts_at < end,
                                         BookingMinute.booking_id != booking.id)
                                  .limit(1).with_for_update())
        if taken is not None:
            continue
        if move_to is not None:
            # Delete before changing the composite FK target. Rollback restores the original hold.
            release(booking)
            booking.booking_date, booking.booking_time = start.date(), start.time()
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
    cafe.settings_version += 1
    cafe.booking_from = cafe.booking_until = None
    cafe.booking_minutes = minutes
    for number, size in enumerate(seats, 1):
        db.session.add(CafeTable(cafe_id=cafe.id, number=number, seats=size))
    db.session.commit()
    click.echo(f"{cafe.name} · " + ("request only" if request_only else f"{minutes} min, table seats {seats}"))


def clear_reminder(booking):
    db.session.execute(db.delete(Notification).where(Notification.reminder_booking_id == booking.id))


@click.command("booking-reminders")
@with_appcontext
def reminders():
    """Run periodically. Each notification is unique for the current confirmation."""
    stamp = now()
    ids = db.session.scalars(db.select(Booking.id).where(Booking.status == "confirmed",
        Booking.booking_date.between(stamp.date(), (stamp + timedelta(days=1)).date()))).all()
    db.session.rollback()
    sent = 0
    for bid in ids:
        cafe, booking = lock_booking(bid)
        stamp = now()
        if (booking.status == "confirmed" and stamp < booking.starts_at <= stamp + timedelta(hours=24)
                and cafe.is_active and cafe.approval_status == "approved"
                and not db.session.scalar(db.select(Notification.id).filter_by(reminder_booking_id=bid)
                                          .with_for_update())):
            db.session.add(Notification(reminder_booking_id=bid, user_id=booking.user_id,
                kind="booking", title="Visit reminder", link_url="/bookings",
                body=f"{cafe.name} · {booking.starts_at:%d %b %Y, %H:%M} IST · Party of {booking.party_size}"))
            sent += 1
        db.session.commit()
    click.echo(f"Reminders sent: {sent}")

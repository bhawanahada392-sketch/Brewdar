"""All settings writes use the same InnoDB cafe lock as booking decisions."""
import re

from flask import abort
import booking_inventory as inv
from models import db, Booking, BookingBlock, CafeTable, ActivityLog


class InvalidFields(ValueError):
    def __init__(self, fields):
        self.fields = fields
        super().__init__("Check the highlighted booking settings.")


class Conflict(ValueError):
    def __init__(self, rows):
        self.ids = [b.id for b in rows]
        super().__init__("These confirmed visits need to be resolved first. Keep their current settings, "
                         "or coordinate a cancellation or time change with the guest.")


def integer(value, limit=2147483647):
    if not re.fullmatch(r"[0-9]{1,10}", value or "") or not 1 <= int(value) <= limit:
        raise ValueError(f"Enter a whole number between 1 and {limit}.")
    return int(value)


def form_value(form, key, parse, errors, hint=None):
    try:
        return parse(form.get(key, ""))
    except ValueError as exc:
        errors[key] = hint or str(exc)
        return None


def table_input(form, key, errors):
    label = form.get("label_" + key, "").strip()
    if len(label) > 60 or (label and not label.isprintable()):
        errors["label_" + key] = "Use a table label of up to 60 characters."
    seats = form_value(form, "seats_" + key, integer, errors)
    return label or None, seats, form.get("active_" + key) == "yes"



def live_visits(cafe):
    """Call only after locking the cafe, including during listing approval."""
    stamp = inv.now()
    locked = db.session.scalars(db.select(Booking).filter_by(cafe_id=cafe.id, status="confirmed")
                                .with_for_update().execution_options(populate_existing=True)).all()
    return [b for b in locked if not b.ends_at or b.ends_at > stamp]


def protect_published_hours(cafe, values, parse_hours):
    if "opening_hours" not in values or values["opening_hours"] == cafe.display_hours:
        return
    hours = parse_hours(values["opening_hours"])
    affected = [row for row in live_visits(cafe)
                if not row.ends_at or not hours or not inv.within_hours(row.starts_at, row.duration_minutes, hours)]
    if affected:
        references = ", ".join(f"#{row.id} ({row.starts_at:%d %b %Y %H:%M} IST)" for row in affected)
        raise ValueError("Cannot verify the new hours for these confirmed visits. Resolve them first: " + references)


def update(cafe, form, actor):
    if any(len(form.getlist(k)) != 1 for k in form):
        raise ValueError("Each setting must be provided once.")
    if form.get("version") != str(cafe.settings_version):
        raise ValueError("Settings changed in another window. Reload and check the current values.")
    action = form.get("operation")
    stamp = inv.now()
    live = live_visits(cafe)
    errors = {}
    if action == "block":
        start = form_value(form, "block_start", inv.parse_wall_time, errors,
                           "Enter a valid start date and time in IST.")
        end = form_value(form, "block_end", inv.parse_wall_time, errors,
                         "Enter a valid end date and time in IST.")
        reason = form.get("reason", "").strip()
        if start and start.year < 1000:
            errors["block_start"] = "Choose a date in year 1000 or later."
        if end and end <= stamp:
            errors["block_end"] = "Choose an end time in the future."
        elif start and end and end <= start:
            errors["block_end"] = "End after the start. For an overnight closure, select the next date."
        if len(reason) > 120:
            errors["reason"] = "Use up to 120 characters."
        if errors:
            raise InvalidFields(errors)
        conflicts = [b for b in live if not b.ends_at or (b.starts_at < end and b.ends_at > start)]
        if conflicts:
            raise Conflict(conflicts)
        if db.session.scalar(db.select(BookingBlock.id).where(BookingBlock.cafe_id == cafe.id,
                BookingBlock.starts_at < end, BookingBlock.ends_at > start).with_for_update().limit(1)):
            raise InvalidFields({"block_end": "A closure already covers part of this interval."})
        db.session.add(BookingBlock(cafe_id=cafe.id, starts_at=start, ends_at=end, reason=reason or None))
        details = {"start": start.isoformat(), "end": end.isoformat()}
    elif action == "unblock":
        bid = integer(form.get("block_id"))
        block = db.session.scalar(db.select(BookingBlock).filter_by(id=bid, cafe_id=cafe.id).with_for_update())
        if not block:
            abort(404)
        details = {"block_id": bid}
        db.session.delete(block)
    elif action == "request":
        if live:
            raise Conflict(live)
        cafe.booking_minutes = cafe.booking_from = cafe.booking_until = None
        details = {"mode": "request only"}
    elif action == "save":
        duration = form_value(form, "minutes", lambda value: integer(value, 1440), errors)
        opening = form_value(form, "opening", inv.parse_clock, errors)
        closing = form_value(form, "closing", inv.parse_clock, errors)
        if opening and closing:
            hours = [(inv.clock_minutes(opening), inv.clock_minutes(closing))]
            if opening == closing:
                errors["closing"] = "Choose a closing time different from the opening time."
            elif duration and duration > (hours[0][1] - hours[0][0]) % 1440:
                errors["minutes"] = "The visit must fit within the daily booking window."
        rows = db.session.scalars(db.select(CafeTable).filter_by(cafe_id=cafe.id)
                                  .order_by(CafeTable.number).with_for_update()).all()
        proposed = {row.number: table_input(form, str(row.number), errors) for row in rows}
        next_number = max(proposed, default=0) + 1
        if form.get("seats_new") or form.get("label_new", "").strip():
            proposed[next_number] = table_input(form, "new", errors)
        labels = set()
        for number, (label, _, _) in proposed.items():
            key = (label or f"Table {number}").casefold()
            if key in labels:
                suffix = number if number != next_number else "new"
                errors[f"label_{suffix}"] = "Choose a different label for this table."
            labels.add(key)
        if errors:
            raise InvalidFields(errors)
        conflicts = []
        for b in live:
            table = proposed.get(b.table_number)
            if (not table or not table[2] or table[1] < b.party_size or duration != b.duration_minutes
                    or not inv.within_hours(b.starts_at, duration, hours)):
                conflicts.append(b)
        if conflicts:
            raise Conflict(conflicts)
        if not any(values[2] for values in proposed.values()):
            raise InvalidFields({"tables": "Add at least one active table, or switch to request only."})
        cafe.booking_minutes, cafe.booking_from, cafe.booking_until = duration, opening, closing
        existing = {r.number:r for r in rows}
        for number, values in proposed.items():
            row = existing.get(number) or CafeTable(cafe_id=cafe.id, number=number)
            row.label, row.seats, row.active = values
            db.session.add(row)
        details = {"hours": [str(opening), str(closing)], "minutes": duration, "tables": proposed}
    else:
        abort(400)
    cafe.settings_version += 1
    db.session.add(ActivityLog(actor_id=actor.id, action="booking_" + action, entity_type="cafe",
                               entity_id=cafe.id, details=details))

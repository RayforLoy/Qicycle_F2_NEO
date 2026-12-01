"""Extract QiCycle F2 ride and fault records from a full Flash backup."""

import argparse
import json
from pathlib import Path
from struct import Struct


FLASH_SIZE = 0x100000
PAGE_SIZE = 0x1000
FDS_DATA_TAG = Struct("<2I").pack(0xDEADC0DE, 0xF11E01FE)
FDS_HEADER = Struct("<4HI")
HISTORY_INDEX = Struct("<4H")
RIDE_INDEX, RIDE_FILE, FAULT_INDEX, FAULT_FILE = range(0xF004, 0xF008)


def clock_fields(raw):
    fields = ("second", "minute", "hour", "day", "weekday", "month", "year_2digit")
    return dict(zip(fields, raw, strict=True))


def decode_ride_record(data, *, ble=False):
    clock, values = (data[:7][::-1], data[7:]) if ble else (data[:7], data[8:14])
    order = "big" if ble else "little"
    return {
        "start_clock": clock_fields(clock),
        "duration_6000_tick_units": int.from_bytes(values[:2], order),
        "distance_100m": int.from_bytes(values[2:4], order),
        "start_soc_raw": values[4],
        "end_soc_raw": values[5],
    }


def decode_fault_record(data, *, ble=False):
    clock = data[:7][::-1] if ble else data[:7]
    return {
        "clock": clock_fields(clock),
        "display_code_bits_12_to_14": data[7],
        "bms_status_low_12": int.from_bytes(data[8:12], "big" if ble else "little"),
        "controller_fault_raw": data[12],
        "soc_raw": data[13],
    }


def fds_records(flash):
    if len(flash) != FLASH_SIZE:
        raise ValueError("expected a full 1 MiB F2 Flash backup")
    found_data_page = False
    for base in range(0, len(flash), PAGE_SIZE):
        if flash[base:base + len(FDS_DATA_TAG)] != FDS_DATA_TAG:
            continue
        found_data_page = True
        offset = base + len(FDS_DATA_TAG)
        page_end = base + PAGE_SIZE
        while offset + FDS_HEADER.size <= page_end:
            key, words, file_id, _, record_id = FDS_HEADER.unpack_from(flash, offset)
            if words == 0xFFFF:
                break
            start = offset + FDS_HEADER.size
            end = start + 4 * words
            if end > page_end:
                raise ValueError(f"FDS record at 0x{offset:05X} exceeds its page")
            if key not in (0, 0xFFFF) and record_id != 0xFFFFFFFF:
                yield file_id, key, record_id, flash[start:end]
            offset = end
    if not found_data_page:
        raise ValueError("no FDS data pages found")


def read_fds_history(flash):
    latest = {}
    for file_id, key, record_id, data in fds_records(flash):
        if RIDE_INDEX <= file_id <= FAULT_FILE:
            previous = latest.get((file_id, key))
            if previous is None or record_id > previous[0]:
                latest[file_id, key] = (record_id, data)
    return latest


def read_index(records, index_file, capacity):
    _, index = records.get((index_file, 1), (0, bytes(HISTORY_INDEX.size)))
    if len(index) != HISTORY_INDEX.size:
        raise ValueError(f"invalid FDS index length for file 0x{index_file:04X}")
    count, newest, unread, unread_slot = HISTORY_INDEX.unpack(index)
    if unread > count or count > capacity or (count and not 1 <= newest <= capacity):
        raise ValueError(f"invalid FDS index values for file 0x{index_file:04X}")
    if unread and not 1 <= unread_slot <= capacity:
        raise ValueError(f"invalid FDS index values for file 0x{index_file:04X}")
    return count, newest, unread, unread_slot


def ride_history(records):
    capacity = 1000
    count, newest, unread, unread_slot = read_index(records, RIDE_INDEX, capacity)
    found = []
    missing = []
    for position in range(count):
        slot = (newest - count + position) % capacity + 1
        item = records.get((RIDE_FILE, slot))
        if item is None or len(item[1]) < 14:
            missing.append(slot)
            continue
        record_id, data = item
        found.append({"slot": slot, "record_id": record_id, **decode_ride_record(data)})

    return {
        "retained_count": count,
        "newest_slot": newest,
        "unread_count": unread,
        "unread_slot": unread_slot,
        "missing_slots": missing,
        "records": found,
    }


def fault_history(records):
    capacity = 150
    count, cursor, unread, unread_slot = read_index(records, FAULT_INDEX, capacity)
    found = {
        slot: {"slot": slot, "record_id": record_id, **decode_fault_record(data)}
        for (file_id, slot), (record_id, data) in records.items()
        if file_id == FAULT_FILE and 1 <= slot <= capacity and len(data) >= 16
    }
    unread_slots = [(unread_slot - 1 - offset) % capacity + 1 for offset in range(unread)]
    return {
        "index_count_raw": count,
        "write_cursor_slot": cursor,
        "unread_count": unread,
        "unread_slot": unread_slot,
        "missing_slots": [slot for slot in unread_slots if slot not in found],
        "records": sorted(found.values(), key=lambda record: record["record_id"]),
    }


def extract_history(flash):
    records = read_fds_history(flash)
    return {
        "rides": ride_history(records),
        "faults": fault_history(records),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flash", type=Path, help="Original full Flash backup")
    parser.add_argument("output", type=Path, help="New JSON file")
    args = parser.parse_args()
    try:
        history = extract_history(args.flash.read_bytes())
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(history, output, indent=2)
            output.write("\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))

    for name, ring in history.items():
        print(f"{name}: {len(ring['records'])} exported, {len(ring['missing_slots'])} missing")


if __name__ == "__main__":
    main()

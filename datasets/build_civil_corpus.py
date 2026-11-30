"""Build a reproducible, offline civil telemetry quality corpus."""

import argparse
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
from zipfile import ZipFile

from .civil_observation import SOURCE_KEYS, replay_observations, validate_observation


ZENODO_DOI = '10.5281/zenodo.15912415'
ZENODO_MD5 = '89a43daeee32079872a3981834759b71'
ZENODO_MEMBER = re.compile(
    r'UAV_telemetry_dataset/(flightplan_drone[12])/message_([0-9]{13})\.json')
UZH_FLIGHTS = {
    'outdoor_forward_1': '73946f3b7feefe93466c0163cf311773abdd8d937a9fdece3561a7af94b0b25c',
    'outdoor_forward_3': 'c61c0aaaf0165a267b9518b6853610f95fe9ffd1cf17b4908964b5159c244679',
    'indoor_45_4': '00382adc12365f0185bdafdf4b694087ca98046d2f2b9493c1b5f48679e3c0ac',
    'outdoor_forward_5': '3f1e69c2ad3582e62f3318592baed9d0676fc0eb4c217560c8b9c00823ccc842',
    'outdoor_45_1': '5f9776431b9f70d792c003fcd9aa403e5ab160a66eaa588bbf7f62f1dd293a83',
}


def split_events(events):
    events = list(events)
    if len({event['event_id'] for event in events}) != len(events):
        raise ValueError('duplicate event ID')
    cut = (3 * len(events) + 2) // 5
    return events[:cut], events[cut:]


def frame(event_id, time, *, target='A', station='S1', mask='0000', **metadata):
    t = 100_000 + time  # Relative synthetic clock; no encounter/site timing.
    def quality(name):
        return {
            'source_id': 'fixture-' + name, 'sensor_time_us': 1000 * t,
            'gateway_recv_time_us': 1000 * t, 'trust_level': 0, 'verify_status': 0,
        }
    radar = dict(target_id=target, quality_meta=quality('radar'), lon=0, lat=0,
                 alt_m=15, radial_speed_m_s=1, azimuth_deg=35, elevation_deg=10)
    optic = dict(target_id=target, quality_meta=quality('optic'), lon=0, lat=0,
                 alt_m=15, ptz_azimuth_deg=36, ptz_elevation_deg=11, estimatedRange=80)
    rf = dict(signal_id='fixture-' + target, quality_meta=quality('rf'),
              center_freq_hz=0, bandwidth_hz=0, power_dbm=0, Link_Type='UNKNOWN',
              recog_confidence=0)
    photo = dict(target_id=target, Sn='fixture-' + target, Link_Type='UNKNOWN',
                 quality_meta=quality('photo'), lon=0, lat=0, Altitude=15, Height=15,
                 Yaw=20, center_freq_hz=0, bandwidth_hz=0)
    return {
        'fusionId': f'{event_id}/{station}/{target}/{t}',
        'timestamp': t, 'target_id': target, 'reportingStation': station,
        'blacklisted': False,
        **{key: [source] if bit == '1' else [] for key, bit, source in
           zip(SOURCE_KEYS, mask, (radar, optic, rf, photo))},
        **metadata,
    }


def observation(count, mask='0000', status=None, **extra):
    return dict(
        sample_count=count, source_mask=mask,
        sampling_status=status or ('INSUFFICIENT_SAMPLES' if count == 1 else 'COMPLETE'),
        **extra,
    )


def simulation_events():
    """Construct fixture events and predeclared data-quality expectations."""
    one = observation(1)
    two = observation(2)
    def event(number, case, steps, expected):
        event_id = f'SIM-{number:02d}'
        return {
            'event_id': event_id, 'provenance': 'SYNTHETIC_FIXTURE', 'case': case,
            'reports': [frame(event_id, time, **extra) for time, extra in steps],
            'expected': expected,
        }

    def masks(number, start):
        variants = [format(i, '04b') for i in range(start, start + 8)]
        return event(number, 'source_presence', [
            (1000 * i, dict(target=f'M{i}', mask=mask)) for i, mask in enumerate(variants)
        ], [observation(1, mask) for mask in variants])

    return [
        event(1, 'interleaved_same_station', [
            (0, {}), (0, dict(target='B')), (1000, {}), (1000, dict(target='B')),
        ], [one, one, two, two]),
        event(2, 'same_id_other_station', [
            (0, {}), (1000, dict(station='S2')), (2000, {}), (3000, dict(station='S2')),
        ], [one, one, two, two]),
        masks(3, 0),
        event(4, 'timing_gap', [(0, {}), (7000, {})],
              [one, observation(2, status='GAPPED')]),
        event(5, 'same_time_duplicate', [(0, {}), (1000, {}), (1000, {})],
              [one, two, observation(2, duplicate_event_count=1)]),
        event(6, 'out_of_order', [(0, {}), (2000, {}), (1000, {})],
              [one, two, observation(2, arrival_status='OUT_OF_ORDER')]),
        event(7, 'interleaved_arrivals_same_station', [
            (0, {}), (0, dict(target='B')), (1000, dict(target='B')), (2000, {}),
        ], [one, one, two, two]),
        masks(8, 8),
        event(9, 'same_time_conflict', [(0, {}), (1000, dict(speed=1)),
                                       (1000, dict(speed=2))],
              [one, two, observation(2, status='CONFLICTING_EVIDENCE',
                                     conflicting_timestamps=[101_000])]),
        event(10, 'late_same_track', [(0, {}), (8000, {}), (1000, {})],
              [one, observation(2, status='GAPPED'),
               observation(2, arrival_status='LATE', late_by_ms=7000)]),
    ]


def uzh_reference(archive_dir, name_prefix=''):
    events = []
    for flight, expected_digest in UZH_FLIGHTS.items():
        archive = archive_dir / f'{name_prefix}{flight}.zip'
        if hashlib.sha256(archive.read_bytes()).hexdigest() != expected_digest:
            raise ValueError(f'unexpected SHA-256 for {flight}')
        member = f'{flight}/leica.txt'
        with ZipFile(archive) as source:
            raw = source.read(member).decode('ascii')
        event = {
            'event_id': 'UZH-' + flight, 'provenance': 'PUBLISHED_LEICA_REFERENCE',
            'archive_sha256': expected_digest, 'license': 'CC BY-NC-SA 3.0',
            'site_category': 'indoor' if flight.startswith('indoor') else 'outdoor',
            'aircraft_category': 'multirotor', 'reports': [], 'source_records': [],
        }
        origin = previous = None
        for line_number, line in enumerate(raw.splitlines(), start=1):
            fields = line.split(',')
            if (len(fields) < 13 or fields[0] != '3' or fields[3] != '2082'
                    or fields[9].split(':')[-1] not in ('0', '1284')):
                continue
            point = tuple(map(float, fields[10:13]))
            if not all(math.isfinite(value) for value in point) or not any(point):
                continue
            stamp = datetime.fromisoformat(fields[1])
            origin = stamp if origin is None else origin
            elapsed = stamp - origin
            time_ms = elapsed // timedelta(milliseconds=1)
            if previous is not None and time_ms < previous + 1000:
                continue
            previous = time_ms
            report = {
                'target_id': flight, 'reportingStation': 'OFFLINE-UZH',
                'timestamp': time_ms, 'aircraft_type': 'multirotor', 'blacklisted': False,
                **{key: [] for key in SOURCE_KEYS},
            }
            event['reports'].append(validate_observation(report))
            event['source_records'].append({
                'member': member, 'line': line_number, 'leica_local_xyz_m': point,
            })
        if len(event['reports']) < 2:
            raise ValueError(f'incomplete reference flight: {flight}')
        events.append(event)
    return events


def zenodo_reference(archive):
    archive = Path(archive)
    payload = archive.read_bytes()
    if hashlib.md5(payload).hexdigest() != ZENODO_MD5:
        raise ValueError('unexpected Zenodo archive checksum')
    digest = hashlib.sha256(payload).hexdigest()
    events = {}
    with ZipFile(archive) as z:
        members = [(match[1], int(match[2]), name) for name in z.namelist()
                   if (match := ZENODO_MEMBER.fullmatch(name))]
        for group, timestamp, name in sorted(members):
            event = events.setdefault(group, {
                'event_id': 'ZENODO-15912415-' + group,
                'provenance': 'PUBLISHED_TELEMETRY_REFERENCE',
                'doi': ZENODO_DOI, 'archive_sha256': digest,
                'license': 'CC BY 4.0', 'reports': [], 'source_records': [],
            })
            raw = json.loads(z.read(name))
            report = {
                'target_id': raw['droneID'], 'reportingStation': 'OFFLINE-ONLY',
                'timestamp': timestamp, 'aircraft_type': None, 'blacklisted': False,
                'latitude': raw['aircraftLatitude'], 'longitude': raw['aircraftLongitude'],
                **{key: [] for key in SOURCE_KEYS},
            }
            event['reports'].append(validate_observation(report))
            event['source_records'].append({
                'member': name, 'reported_altitude_m_datum_unknown': raw['aircraftAltitude'],
                'reported_gimbal_pitch_deg': raw['gimbal_PITCH'],
                'reported_gimbal_yaw_deg': raw['gimbal_YAW'],
                'reported_aircraft_heading_deg': raw['headingDroneDegress'],
            })
    if set(events) != {'flightplan_drone1', 'flightplan_drone2'}:
        raise ValueError('unexpected Zenodo source groups')
    return list(events.values())


def write_jsonl(path, records):
    with path.open('w', encoding='utf-8', newline='\n') as out:
        for record in records:
            out.write(json.dumps(record, ensure_ascii=False, separators=(',', ':'),
                                 allow_nan=False) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--zenodo-zip', type=Path)
    parser.add_argument('--uzh-archive-dir', type=Path)
    parser.add_argument('--uzh-filename-prefix', default='')
    args = parser.parse_args()
    train, evaluation = split_events(simulation_events())
    reference = zenodo_reference(args.zenodo_zip) if args.zenodo_zip else None
    uzh = uzh_reference(args.uzh_archive_dir, args.uzh_filename_prefix) if args.uzh_archive_dir else None
    for event in train + evaluation:
        rows = replay_observations(event['reports'])
        if len(rows) != len(event['expected']) or any(
                {key: row[key] for key in expected} != expected
                for row, expected in zip(rows, event['expected'])):
            raise ValueError('fixture expectation failed: ' + event['event_id'])
    args.out.mkdir(parents=True, exist_ok=True)
    write_jsonl(args.out / 'simulation_train.jsonl', train)
    write_jsonl(args.out / 'simulation_evaluation.jsonl', evaluation)
    write_jsonl(args.out / 'blind_simulation_inputs.jsonl', (
        {'event_id': event['event_id'], 'reports': event['reports']}
        for event in train + evaluation
    ))
    if reference is not None:
        write_jsonl(args.out / 'telemetry_reference.jsonl', reference)
    if uzh is not None:
        uzh_train, uzh_evaluation = split_events(uzh)
        write_jsonl(args.out / 'uzh_reference_train.jsonl', uzh_train)
        write_jsonl(args.out / 'uzh_reference_evaluation.jsonl', uzh_evaluation)
    for name, items in (('simulation train', train), ('simulation evaluation', evaluation),
                        ('published telemetry reference', reference or []),
                        ('published Leica reference', uzh or [])):
        print(f'{name}: {len(items)} events, {sum(len(e["reports"]) for e in items)} reports')


if __name__ == '__main__':
    main()

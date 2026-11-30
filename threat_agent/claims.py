"""Controlled statements about input evidence, never a threat scoring policy."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re


VERSION = 'controlled-claims-v1'
# Units follow the existing fusion contract. Arbitrary JSON metadata is not evidence.
NUMERIC_UNITS = {
    '/fusion/speed': 'm/s', '/fusion/heading': 'deg', '/fusion/altitudeM': 'm',
    '/fusion/latitude': 'deg', '/fusion/longitude': 'deg',
    '/fusion/horizontalRangeM': 'm', '/fusion/distanceToDeviceM': 'm',
    '/fusion/confidence': '1',
}


def resolve_evidence_ref(document, ref):
    if not isinstance(ref, str) or not ref.startswith('/'):
        return False, None
    node = document
    for part in ref[1:].split('/'):
        part = part.replace('~1', '/').replace('~0', '~')
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isascii() and part.isdecimal() and int(part) < len(node):
            node = node[int(part)]
        else:
            return False, None
    return True, node


def _empty_evidence_ref(view, ref):
    found, value = resolve_evidence_ref(view, ref)
    return found and (value is None
                      or isinstance(value, str) and not value.strip()
                      or isinstance(value, (list, dict)) and not value)


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode('utf-8')).hexdigest()


class ClaimVerifier:
    """Deterministic verifier; model text is never rendered as a verified fact."""

    def __init__(self, profiles=None):
        self._profiles = copy.deepcopy({} if profiles is None else profiles)
        if not isinstance(self._profiles, dict):
            raise ValueError('profiles must be a local mapping')
        for name, profile in self._profiles.items():
            self._validate_profile(name, profile)

    @staticmethod
    def _validate_profile(name, profile):
        fields = {
            'above_upper_fence': {'reference_values'},
            'persistent_above': {'threshold', 'duration_ms', 'max_gap_ms'},
            'difference_exceeds_uncertainty': {'reference_value', 'u_observed',
                'u_reference', 'correlation', 'coverage_factor'},
        }
        if (not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', name)
                or not isinstance(profile, dict) or not isinstance(profile.get('kind'), str)
                or profile['kind'] not in fields):
            raise ValueError('invalid verification profile')
        base = {'kind', 'field_ref', 'unit', 'source', 'version'}
        if not base <= profile.keys() or set(profile) - base - fields[profile['kind']]:
            raise ValueError('invalid profile fields')
        if (not isinstance(profile['field_ref'], str) or profile['field_ref'] not in NUMERIC_UNITS
                or profile['unit'] != NUMERIC_UNITS[profile['field_ref']]
                or any(not isinstance(profile[k], str) or not profile[k].strip()
                       for k in ('source', 'version'))):
            raise ValueError('profile requires matching units and documented provenance')
        for key in fields[profile['kind']] - {'reference_values'}:
            if key in profile and not _number(profile[key]):
                raise ValueError('profile values must be finite numbers')
        for key in ('duration_ms', 'max_gap_ms'):
            if key in profile and (type(profile[key]) is not int or profile[key] <= 0):
                raise ValueError('time windows must be positive integer milliseconds')
        for key in ('u_observed', 'u_reference'):
            if key in profile and profile[key] < 0:
                raise ValueError('standard uncertainty cannot be negative')
        if 'correlation' in profile and not -1 <= profile['correlation'] <= 1:
            raise ValueError('correlation out of range')
        if 'coverage_factor' in profile and profile['coverage_factor'] <= 0:
            raise ValueError('coverage factor must be positive')
        if 'reference_values' in profile and (
                not isinstance(profile['reference_values'], list)
                or not all(_number(v) for v in profile['reference_values'])):
            raise ValueError('baseline must contain finite numeric observations')

    def describe_profiles(self):
        """Expose selectable IDs, not model-editable rules or baseline samples."""
        return [{'profile_id': name, **{key: p[key] for key in
                 ('kind', 'field_ref', 'unit', 'version')}}
                for name, p in sorted(self._profiles.items())]

    def verify(self, factors, view):
        checks, verified = [], []
        evidence_checks = self._evidence_checks(view)
        for index, factor in enumerate(factors):
            refs = factor.get('refs')
            skipped_refs = ([ref for ref in refs if _empty_evidence_ref(view, ref)]
                            if isinstance(refs, list) else [])
            if skipped_refs:
                remaining_refs = [ref for ref in refs if ref not in skipped_refs]
                if remaining_refs:
                    check = self._check({**factor, 'refs': remaining_refs}, view)
                else:
                    check = {'status': 'SKIPPED', 'reason_code': 'EMPTY_REFERENCED_VALUE'}
                check['skipped_refs'] = skipped_refs
            else:
                check = self._check(factor, view)
            if check['status'] != 'SUPPORTED':
                check.pop('statement', None)
            check['factor_index'] = index
            checks.append(check)
            if check['status'] == 'SUPPORTED':
                verified.append({'statement': check['statement'], 'refs': check['refs']})
        supported = (bool(verified) and not evidence_checks
                     and all(c['status'] in ('SUPPORTED', 'SKIPPED') for c in checks))
        reasoning = '；'.join(f['statement'] for f in verified) or '没有通过核验的受控事实声明'
        for check in evidence_checks:
            if check['status'] == 'CONFLICTING_EVIDENCE':
                reasoning += '；输入存在同一观测数值冲突：' + '、'.join(check['refs'])
            elif check['reason_code'] == 'MISSING_KINEMATICS':
                reasoning += '；缺少运动或位置字段：' + '、'.join(check['refs'])
            elif check['reason_code'] == 'SOURCE_IDENTITY_UNVERIFIABLE':
                reasoning += '；输入包含无法核验的观测身份：' + '、'.join(check['refs'])
        reasoning += '。仅核验输入事实，分数和等级尚未核验。'
        return {
            'status': 'SUPPORTED' if supported else 'REQUIRES_REVIEW',
            'scope': 'input_evidence_consistency', 'version': VERSION,
            'evidence_sha256': _digest(view), 'profiles_sha256': _digest(self._profiles),
            'checks': checks,
            'evidence_checks': evidence_checks,
            'verified_factors': verified, 'reasoning': reasoning,
        }

    @staticmethod
    def _evidence_checks(view):
        """Detect definite duplicate-observation conflicts even if the model omits them.

        Measurements at different times or from different sensors are not compared:
        their differences need alignment and an uncertainty model, not exact equality.
        """
        checks, seen_fusion, seen_sources = [], {}, {}
        fusion = view.get('fusion', {})
        rows = [('/fusion', fusion)] + [
            (f'/history/{i}', row) for i, row in enumerate(view.get('history', []))]
        sources = {'sourceRadarTargets': 'target_id', 'sourceOpticTargets': 'target_id',
                   'sourceRadioSignalEntitys': 'signal_id',
                   'sourceRadioPhotoTargetEntitys': 'target_id'}

        def compare(seen, identity, root, fields, code):
            for field, value in fields.items():
                if not _number(value):
                    continue
                key, ref = (identity, field), f'{root}/{field}'
                if key in seen and seen[key][0] != value:
                    checks.append({'status': 'CONFLICTING_EVIDENCE', 'reason_code': code,
                                   'refs': [seen[key][1], ref]})
                else:
                    seen[key] = (value, ref)

        for root, row in rows:
            station, target, timestamp = (row.get(k) for k in
                                           ('reportingStation', 'target_id', 'timestamp'))
            if (isinstance(station, str) and isinstance(target, str)
                    and type(timestamp) is int):
                identity = (station, target, timestamp)
                fields = {ref.rsplit('/', 1)[1]: row.get(ref.rsplit('/', 1)[1])
                          for ref in NUMERIC_UNITS}
                compare(seen_fusion, identity, root, fields, 'INPUT_DUPLICATE_VALUE_CONFLICT')
            for name, id_field in sources.items():
                for index, entry in enumerate(row.get(name, [])):
                    quality = entry.get('quality_meta', {})
                    source_id, sensor_time, object_id = (quality.get('source_id'),
                        quality.get('sensor_time_us'), entry.get(id_field))
                    version = quality.get('msg_version')
                    if (not isinstance(source_id, str) or type(sensor_time) is not int
                            or type(object_id) not in (str, int)
                            or type(version) not in (str, int, type(None))):
                        checks.append({'status': 'INSUFFICIENT_EVIDENCE',
                            'reason_code': 'SOURCE_IDENTITY_UNVERIFIABLE',
                            'refs': [f'{root}/{name}/{index}/{id_field}',
                                     f'{root}/{name}/{index}/quality_meta']})
                        continue
                    identity = (name, source_id, sensor_time, object_id, version)
                    compare(seen_sources, identity, f'{root}/{name}/{index}', entry,
                            'SOURCE_DUPLICATE_VALUE_CONFLICT')
        missing = view.get('derived_features', {}).get('missing_fields', [])
        refs = [f'/fusion/{name}' for name in ('latitude', 'longitude', 'speed', 'heading')
                if name in missing]
        if refs:
            checks.append({'status': 'INSUFFICIENT_EVIDENCE',
                           'reason_code': 'MISSING_KINEMATICS', 'refs': refs})
        return checks

    def _check(self, factor, view):
        claim = factor.get('claim')
        kinds = {'numeric_equals', 'above_upper_fence', 'persistent_above',
                 'difference_exceeds_uncertainty'}
        if (not isinstance(claim, dict) or not isinstance(claim.get('kind'), str)
                or claim['kind'] not in kinds):
            return {'status': 'UNVERIFIABLE', 'reason_code': 'UNSUPPORTED_CLAIM'}
        kind = claim['kind']
        expected_keys = {'kind', 'value'} if kind == 'numeric_equals' else {'kind', 'profile_id'}
        if set(claim) != expected_keys:
            return {'status': 'UNVERIFIABLE', 'reason_code': 'INVALID_CLAIM'}
        refs = factor.get('refs')
        if (not isinstance(refs, list) or len(refs) != 1
                or not isinstance(refs[0], str) or refs[0] not in NUMERIC_UNITS):
            return {'status': 'UNVERIFIABLE', 'reason_code': 'UNSUPPORTED_EVIDENCE'}
        ref = refs[0]
        value = view.get('fusion', {}).get(ref.rsplit('/', 1)[1])
        if not _number(value):
            return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'MISSING_NUMERIC_VALUE'}
        if kind != 'numeric_equals':
            profile_id = claim['profile_id']
            profile = self._profiles.get(profile_id) if isinstance(profile_id, str) else None
            if not profile:
                return {'status': 'UNVERIFIABLE', 'reason_code': 'PROFILE_NOT_REGISTERED'}
            if profile['field_ref'] != ref or profile['kind'] != kind:
                return {'status': 'UNVERIFIABLE', 'reason_code': 'PROFILE_SCOPE_MISMATCH'}
            if kind == 'above_upper_fence':
                check = self._upper_fence(value, profile)
            elif kind == 'persistent_above':
                check = self._persistence(view, profile)
            else:
                check = self._difference(value, profile)
            check.update(profile_id=profile_id, profile_version=profile['version'],
                         refs=check.get('refs', refs), unit=profile['unit'], observed=value)
            return check
        if not _number(claim['value']):
            return {'status': 'UNVERIFIABLE', 'reason_code': 'INVALID_CLAIM'}
        passed = value == claim['value']
        return {'status': 'SUPPORTED' if passed else 'CONTRADICTED',
                'reason_code': 'VALUE_MATCH' if passed else 'VALUE_MISMATCH',
                'refs': refs, 'observed': value, 'expected': claim['value'],
                'unit': NUMERIC_UNITS[ref],
                'statement': f'输入报告 {ref} = {value} {NUMERIC_UNITS[ref]}'}

    @staticmethod
    def _upper_fence(value, profile):
        values = sorted(profile.get('reference_values', []))
        if len(values) < 4:
            return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'BASELINE_TOO_SMALL'}

        def quantile(fraction):
            # Explicit linear interpolation at (n-1)*p; no library-dependent defaults.
            position = (len(values) - 1) * fraction
            index = int(position)
            return values[index] + (values[min(index + 1, len(values) - 1)]
                                     - values[index]) * (position - index)

        q1, q3 = quantile(.25), quantile(.75)
        iqr = q3 - q1
        upper = q3 + 1.5 * iqr
        if not _number(upper) or iqr <= 0:
            return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'DEGENERATE_BASELINE'}
        return {'status': 'SUPPORTED' if value > upper else 'CONTRADICTED',
                'reason_code': 'UPPER_FENCE_COMPARISON', 'upper_fence': upper,
                'q1': q1, 'q3': q3, 'reference_count': len(values),
                'statement': f"输入报告 {profile['field_ref']} = {value} {profile['unit']}，"
                             f"超过登记参考样本上围栏 {upper} {profile['unit']}（Q3+1.5×IQR）"}

    @staticmethod
    def _persistence(view, profile):
        if not {'threshold', 'duration_ms', 'max_gap_ms'} <= profile.keys():
            return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'MISSING_WINDOW_DEFINITION'}
        fusion = view.get('fusion', {})
        now = fusion.get('timestamp')
        if (type(now) is not int or not fusion.get('target_id')
                or not fusion.get('reportingStation')):
            return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'MISSING_TEMPORAL_IDENTITY'}
        start = now - profile['duration_ms']
        field = profile['field_ref'].rsplit('/', 1)[1]
        identity_scope = (view.get('temporal_evidence', {}).get('policy', {})
                          .get('identity_scope', 'station_target'))
        samples, refs = {}, []
        rows = [(f'/history/{i}', row) for i, row in enumerate(view.get('history', []))]
        rows.append(('/fusion', fusion))
        for root, row in rows:
            timestamp = row.get('timestamp')
            if type(timestamp) is not int:
                return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'INVALID_SAMPLE_TIME'}
            if not start <= timestamp <= now:
                continue
            identity_fields = (('target_id',) if identity_scope == 'target_id'
                               else ('target_id', 'reportingStation'))
            if any(row.get(k) != fusion[k] for k in identity_fields):
                return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'SAMPLE_IDENTITY_MISMATCH'}
            value = row.get(field)
            if not _number(value):
                return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'MISSING_SAMPLE_VALUE'}
            if timestamp in samples and samples[timestamp] != value:
                return {'status': 'CONFLICTING_EVIDENCE', 'reason_code': 'DUPLICATE_TIME_CONFLICT'}
            samples[timestamp] = value
            refs.extend([f'{root}/{field}', f'{root}/timestamp'])
        times = sorted(samples)
        if any(v <= profile['threshold'] for v in samples.values()):
            return {'status': 'CONTRADICTED', 'reason_code': 'WINDOW_COUNTEREXAMPLE', 'refs': refs}
        if (len(times) < 2 or times[0] != start or times[-1] != now
                or any(b - a > profile['max_gap_ms'] for a, b in zip(times, times[1:]))):
            return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'INCOMPLETE_SAMPLE_WINDOW'}
        return {'status': 'SUPPORTED', 'reason_code': 'ALL_OBSERVED_SAMPLES_SATISFY',
                'refs': refs, 'sample_count': len(times), 'start_ms': start, 'end_ms': now,
                'threshold': profile['threshold'], 'max_gap_ms': profile['max_gap_ms'],
                'statement': f"在 [{start}, {now}] ms 的 {len(times)} 个有效采样中，"
                             f"{profile['field_ref']} 均大于 {profile['threshold']} "
                             f"{profile['unit']}；不推断采样间隙内的连续状态"}

    @staticmethod
    def _difference(value, profile):
        required = {'reference_value', 'u_observed', 'u_reference', 'correlation', 'coverage_factor'}
        if not required <= profile.keys():
            return {'status': 'INSUFFICIENT_EVIDENCE', 'reason_code': 'MISSING_UNCERTAINTY_BUDGET'}
        u1, u2, rho = profile['u_observed'], profile['u_reference'], profile['correlation']
        try:
            variance = u1 ** 2 + u2 ** 2 - 2 * rho * u1 * u2
            if not _number(variance) or variance < 0:
                return {'status': 'UNVERIFIABLE', 'reason_code': 'NUMERIC_OVERFLOW'}
            expanded = profile['coverage_factor'] * math.sqrt(variance)
            difference = abs(value - profile['reference_value'])
        except OverflowError:
            return {'status': 'UNVERIFIABLE', 'reason_code': 'NUMERIC_OVERFLOW'}
        if not _number(expanded) or not _number(difference):
            return {'status': 'UNVERIFIABLE', 'reason_code': 'NUMERIC_OVERFLOW'}
        return {'status': 'SUPPORTED' if difference > expanded else 'CONTRADICTED',
                'reason_code': 'EXPANDED_UNCERTAINTY_COMPARISON',
                'absolute_difference': difference, 'expanded_uncertainty': expanded,
                'coverage_factor': profile['coverage_factor'], 'correlation': rho,
                'reference_value': profile['reference_value'],
                'statement': f"{profile['field_ref']} 与登记参考值之差的绝对值 "
                             f"{difference} {profile['unit']} 超过差值的扩展不确定度 "
                             f"{expanded} {profile['unit']}；不表示业务重要性或事件概率"}

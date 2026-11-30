"""Deterministic geometry and motion facts. These facts never assign a threat level."""
from __future__ import annotations

import math


def _haversine_m(lat1, lon1, lat2, lon2):
    radius = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (math.sin(dphi / 2) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2)
    return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))


def _bearing_deg(lat1, lon1, lat2, lon2):
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = (math.cos(phi1) * math.sin(phi2)
         - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda))
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _angle_delta(a, b):
    return abs((a - b + 180.0) % 360.0 - 180.0)


def derive_features(fusion, operation, history):
    required_geometry = {'latitude', 'longitude'}
    required_motion = {'speed', 'heading'}
    present = {key for key, value in fusion.items() if value is not None}
    missing = sorted((required_geometry | required_motion) - present)
    result = {
        'geometry_available': required_geometry <= present,
        'motion_available': required_motion <= present,
        'missing_fields': missing,
        'source_refs': ['/operation/defense_center/0', '/operation/protected_zone/0'],
    }
    if not result['geometry_available']:
        return result

    center = operation['defense_center'][0]
    horizontal_m = _haversine_m(
        fusion['latitude'], fusion['longitude'], center['lat'], center['lon']
    )
    result['center_horizontal_distance_m'] = round(horizontal_m, 3)
    result['source_refs'].extend(['/fusion/latitude', '/fusion/longitude'])
    if not result['motion_available']:
        return result

    bearing_to_center = _bearing_deg(
        fusion['latitude'], fusion['longitude'], center['lat'], center['lon']
    )
    heading_error = _angle_delta(fusion['heading'], bearing_to_center)
    closing_speed = fusion['speed'] * math.cos(math.radians(heading_error))
    result.update({
        'bearing_to_center_deg': round(bearing_to_center, 3),
        'heading_error_to_center_deg': round(heading_error, 3),
        'closing_speed_to_center_m_s': round(closing_speed, 3),
    })
    result['source_refs'].extend(['/fusion/heading', '/fusion/speed'])
    time_to_zone = {}
    for name, radius in operation['protected_zone'][0].items():
        if horizontal_m <= radius:
            seconds = 0.0
        elif closing_speed > 0.01:
            seconds = (horizontal_m - radius) / closing_speed
        else:
            seconds = None
        time_to_zone[name] = None if seconds is None else round(seconds, 3)
    result['time_to_protected_radius_s'] = time_to_zone

    trend = None
    if history:
        previous = history[-1]
        previous_present = {key for key, value in previous.items() if value is not None}
        if {'timestamp', 'latitude', 'longitude', 'altitudeM', 'speed'} <= previous_present \
                and {'timestamp', 'altitudeM'} <= present:
            delta_s = (fusion['timestamp'] - previous['timestamp']) / 1000.0
            if delta_s > 0:
                previous_distance = _haversine_m(
                    previous['latitude'], previous['longitude'], center['lat'], center['lon']
                )
                trend = {
                    'interval_s': round(delta_s, 3),
                    'center_distance_change_m_s': round((horizontal_m - previous_distance) / delta_s, 3),
                    'altitude_change_m_s': round((fusion['altitudeM'] - previous['altitudeM']) / delta_s, 3),
                    'speed_change_m_s2': round((fusion['speed'] - previous['speed']) / delta_s, 3),
                }
                result['source_refs'].append('/history')
    result['short_term_trend'] = trend
    return result

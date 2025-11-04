import argparse
import fnmatch
import json
import logging
import math
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import ezdxf
import numpy as np
import yaml
from ezdxf.entities import DXFEntity
from ezdxf.entities import factory
from ezdxf.layouts import Modelspace
from ezdxf.math import Vec3


logger = logging.getLogger(__name__)


@dataclass
class ReferenceFrame:
    shape: str
    bbox: Dict[str, List[float]]
    center: Tuple[float, float]
    radius: float = 0.0
    layer: str = "0"
    color: Optional[int] = None
    linetype: Optional[str] = None
    polygon: Optional[List[Tuple[float, float]]] = None


@dataclass
class CleaningConfig:
    frame_layer_pattern: str = "RP"
    output_suffix: str = ".cleaned"
    tolerance: float = 1e-3


def load_cleaning_config(config_path: Path) -> CleaningConfig:
    config = CleaningConfig()
    if not config_path.exists():
        return config

    try:
        with config_path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except Exception as exc:
        logger.warning("Unable to read config %s: %s", config_path, exc)
        return config

    section = data.get("cleaning", data)
    
    frame_layer = section.get("frame_layer_pattern") or section.get("frame_layer")
    if isinstance(frame_layer, str):
        config.frame_layer_pattern = frame_layer.strip().upper()
    
    output_suffix = section.get("output_suffix")
    if isinstance(output_suffix, str):
        config.output_suffix = output_suffix
    
    tolerance = section.get("tolerance")
    if isinstance(tolerance, (int, float)) and tolerance >= 0:
        config.tolerance = float(tolerance)

    return config


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("ezdxf").setLevel(logging.ERROR)


def _points_to_bbox(points: List[Tuple[float, float]]) -> Optional[Dict[str, List[float]]]:
    if not points:
        return None
    array = np.array(points, dtype=float)
    mins = array.min(axis=0)
    maxs = array.max(axis=0)
    return {"min": mins.tolist(), "max": maxs.tolist()}


def _basic_entity_bbox(entity: DXFEntity) -> Optional[Dict[str, List[float]]]:
    dxftype = entity.dxftype()
    if dxftype == "LINE":
        start = entity.dxf.start
        end = entity.dxf.end
        return _points_to_bbox([(start.x, start.y), (end.x, end.y)])
    if dxftype == "LWPOLYLINE":
        vertices = [(vertex[0], vertex[1]) for vertex in entity.get_points("xy")]
        return _points_to_bbox(vertices)
    if dxftype == "POLYLINE":
        points: List[Tuple[float, float]] = []
        vertices_attr = getattr(entity, "vertices", None)
        if callable(vertices_attr):
            vertices_iter = vertices_attr()
        else:
            vertices_iter = vertices_attr or []
        for vertex in vertices_iter:
            try:
                raw_location = vertex.dxf.location
            except AttributeError:
                raw_location = (vertex.dxf.x, vertex.dxf.y, getattr(vertex.dxf, "z", 0.0))
            location = Vec3(raw_location)
            points.append((location.x, location.y))
        return _points_to_bbox(points)
    if dxftype == "CIRCLE":
        center = entity.dxf.center
        radius = float(entity.dxf.radius)
        return _points_to_bbox(
            [(center.x - radius, center.y - radius), (center.x + radius, center.y + radius)]
        )
    if dxftype == "ARC":
        center = entity.dxf.center
        radius = float(entity.dxf.radius)
        return _points_to_bbox(
            [(center.x - radius, center.y - radius), (center.x + radius, center.y + radius)]
        )
    return None


def _make_frame_from_polygon(
    polygon: List[Tuple[float, float]],
    layer: str,
    color: Optional[int],
    linetype: Optional[str],
) -> ReferenceFrame:
    if not polygon:
        raise ValueError("Polygon required")
    xs = [pt[0] for pt in polygon]
    ys = [pt[1] for pt in polygon]
    min_x = min(xs)
    max_x = max(xs)
    min_y = min(ys)
    max_y = max(ys)
    center_x = (min_x + max_x) * 0.5
    center_y = (min_y + max_y) * 0.5
    radius = max(max_x - min_x, max_y - min_y) * 0.5
    bbox = {"min": [min_x, min_y], "max": [max_x, max_y]}
    return ReferenceFrame(
        shape="polygon",
        bbox=bbox,
        center=(center_x, center_y),
        radius=radius,
        layer=layer,
        color=color if isinstance(color, int) else None,
        linetype=str(linetype) if linetype else None,
        polygon=polygon,
    )


def _make_frame_from_bbox(
    bbox: Dict[str, List[float]],
    layer: str,
    color: Optional[int],
    linetype: Optional[str],
) -> ReferenceFrame:
    min_x, min_y = bbox["min"]
    max_x, max_y = bbox["max"]
    center_x = (min_x + max_x) * 0.5
    center_y = (min_y + max_y) * 0.5
    radius = max(max_x - min_x, max_y - min_y) * 0.5
    return ReferenceFrame(
        shape="bbox",
        bbox={"min": [min_x, min_y], "max": [max_x, max_y]},
        center=(center_x, center_y),
        radius=radius,
        layer=layer,
        color=color if isinstance(color, int) else None,
        linetype=str(linetype) if linetype else None,
        polygon=None,
    )


def _make_frame_from_circle(circle: DXFEntity) -> Optional[ReferenceFrame]:
    try:
        center_vec = Vec3(circle.dxf.center)
        radius = float(circle.dxf.radius)
    except Exception:
        return None
    if radius <= 0:
        return None
    bbox = {
        "min": [center_vec.x - radius, center_vec.y - radius],
        "max": [center_vec.x + radius, center_vec.y + radius],
    }
    return ReferenceFrame(
        shape="circle",
        bbox=bbox,
        center=(center_vec.x, center_vec.y),
        radius=radius,
        layer=circle.dxf.layer,
        color=getattr(circle.dxf, "color", None),
        linetype=getattr(circle.dxf, "linetype", None),
    )


def _detect_frame_in_modelspace(modelspace: Modelspace, layer_pattern: str) -> Optional[ReferenceFrame]:
    if not layer_pattern:
        return None
    pattern = layer_pattern.upper()
    best_circle: Optional[ReferenceFrame] = None
    best_circle_radius = -math.inf
    best_bbox_frame: Optional[ReferenceFrame] = None
    best_bbox_area = -math.inf
    combined_bbox: Optional[Dict[str, List[float]]] = None

    for entity in modelspace:
        layer_name = getattr(entity.dxf, "layer", "")
        if not layer_name:
            continue
        if not fnmatch.fnmatchcase(layer_name.upper(), pattern):
            continue
        dxftype = entity.dxftype()
        if dxftype == "CIRCLE":
            frame = _make_frame_from_circle(entity)
            if frame and frame.radius > best_circle_radius:
                best_circle = frame
                best_circle_radius = frame.radius
            if frame:
                if combined_bbox is None:
                    combined_bbox = frame.bbox.copy()
                else:
                    combined_bbox = {
                        "min": [
                            min(combined_bbox["min"][0], frame.bbox["min"][0]),
                            min(combined_bbox["min"][1], frame.bbox["min"][1]),
                        ],
                        "max": [
                            max(combined_bbox["max"][0], frame.bbox["max"][0]),
                            max(combined_bbox["max"][1], frame.bbox["max"][1]),
                        ],
                    }
            continue

        if dxftype in {"LWPOLYLINE", "POLYLINE"}:
            is_closed = False
            try:
                is_closed = bool(getattr(entity, "closed", False))
            except Exception:
                is_closed = False
            if not is_closed:
                try:
                    is_closed = bool(entity.is_closed)
                except Exception:
                    pass
            if not is_closed:
                try:
                    points = list(entity.get_points("xy"))
                    if points and len(points) >= 3 and (abs(points[0][0] - points[-1][0]) <= 1e-6) and (
                        abs(points[0][1] - points[-1][1]) <= 1e-6
                    ):
                        is_closed = True
                except Exception:
                    pass
            if is_closed:
                try:
                    if dxftype == "LWPOLYLINE":
                        poly_points = [(pt[0], pt[1]) for pt in entity.get_points("xy")]
                    else:
                        poly_points = []
                        for vertex in entity.vertices():
                            location = Vec3(getattr(vertex.dxf, "location", (vertex.dxf.x, vertex.dxf.y, getattr(vertex.dxf, "z", 0.0))))
                            poly_points.append((location.x, location.y))
                except Exception:
                    poly_points = []
                if len(poly_points) >= 3:
                    if poly_points[0] == poly_points[-1]:
                        poly_points = poly_points[:-1]
                    bbox = _points_to_bbox(poly_points)
                    if bbox:
                        width = bbox["max"][0] - bbox["min"][0]
                        height = bbox["max"][1] - bbox["min"][1]
                        area = width * height
                        if width > 0 and height > 0 and area > best_bbox_area:
                            best_bbox_frame = _make_frame_from_polygon(
                                poly_points,
                                layer=layer_name,
                                color=getattr(entity.dxf, "color", None),
                                linetype=getattr(entity.dxf, "linetype", None),
                            )
                            best_bbox_area = area
                        if combined_bbox is None:
                            combined_bbox = bbox.copy()
                        else:
                            combined_bbox = {
                                "min": [
                                    min(combined_bbox["min"][0], bbox["min"][0]),
                                    min(combined_bbox["min"][1], bbox["min"][1]),
                                ],
                                "max": [
                                    max(combined_bbox["max"][0], bbox["max"][0]),
                                    max(combined_bbox["max"][1], bbox["max"][1]),
                                ],
                            }
                        continue

        bbox = _basic_entity_bbox(entity)
        if bbox:
            if combined_bbox is None:
                combined_bbox = bbox.copy()
            else:
                combined_bbox = {
                    "min": [
                        min(combined_bbox["min"][0], bbox["min"][0]),
                        min(combined_bbox["min"][1], bbox["min"][1]),
                    ],
                    "max": [
                        max(combined_bbox["max"][0], bbox["max"][0]),
                        max(combined_bbox["max"][1], bbox["max"][1]),
                    ],
                }

    if best_bbox_frame:
        return best_bbox_frame
    if best_circle:
        return best_circle
    if combined_bbox:
        return _make_frame_from_bbox(
            combined_bbox,
            layer=layer_pattern,
            color=None,
            linetype=None,
        )
    return None


def _point_distance(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _dedupe_points(points: Iterable[Tuple[float, float]], tolerance: float) -> List[Tuple[float, float]]:
    result: List[Tuple[float, float]] = []
    tol = max(tolerance, 1e-6)
    for pt in points:
        if not result or _point_distance(result[-1], pt) > tol:
            result.append(pt)
    return result


def _point_inside_frame(frame: ReferenceFrame, x: float, y: float, tolerance: float) -> bool:
    tol = max(tolerance, 0.0)
    if frame.polygon:
        min_x = frame.bbox["min"][0] - tol
        min_y = frame.bbox["min"][1] - tol
        max_x = frame.bbox["max"][0] + tol
        max_y = frame.bbox["max"][1] + tol
        if x < min_x or x > max_x or y < min_y or y > max_y:
            return False

        inside = False
        pts = frame.polygon
        n = len(pts)
        j = n - 1
        for i in range(n):
            xi, yi = pts[i]
            xj, yj = pts[j]
            intersect = ((yi > y) != (yj > y)) and (
                x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi
            )
            if intersect:
                inside = not inside
            j = i
        if inside:
            return True
        # Allow border tolerance by checking distance to edges
        for i in range(n):
            xi, yi = pts[i]
            xj, yj = pts[(i + 1) % n]
            vx = xj - xi
            vy = yj - yi
            length_sq = vx * vx + vy * vy
            if length_sq <= 1e-12:
                continue
            t = ((x - xi) * vx + (y - yi) * vy) / length_sq
            t = max(0.0, min(1.0, t))
            proj_x = xi + t * vx
            proj_y = yi + t * vy
            dist_sq = (proj_x - x) ** 2 + (proj_y - y) ** 2
            if dist_sq <= tol * tol:
                return True
        return False
    if frame.shape == "circle":
        radius = frame.radius + tol
        dx = x - frame.center[0]
        dy = y - frame.center[1]
        return dx * dx + dy * dy <= radius * radius
    min_x = frame.bbox["min"][0] - tol
    min_y = frame.bbox["min"][1] - tol
    max_x = frame.bbox["max"][0] + tol
    max_y = frame.bbox["max"][1] + tol
    return min_x <= x <= max_x and min_y <= y <= max_y


def _compute_frame_edges(frame: ReferenceFrame, steps: int = 64) -> List[Tuple[Tuple[float, float], Tuple[float, float]]]:
    if frame.polygon:
        polygon = frame.polygon
    elif frame.shape == "circle":
        polygon = [
            (
                frame.center[0] + frame.radius * math.cos(2 * math.pi * i / steps),
                frame.center[1] + frame.radius * math.sin(2 * math.pi * i / steps),
            )
            for i in range(steps)
        ]
    else:
        polygon = [
            (frame.bbox["min"][0], frame.bbox["min"][1]),
            (frame.bbox["max"][0], frame.bbox["min"][1]),
            (frame.bbox["max"][0], frame.bbox["max"][1]),
            (frame.bbox["min"][0], frame.bbox["max"][1]),
        ]
    edges: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
    count = len(polygon)
    for index in range(count):
        a = polygon[index]
        b = polygon[(index + 1) % count]
        edges.append((a, b))
    return edges


def _segment_intersection(
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    q1: Tuple[float, float],
    q2: Tuple[float, float],
    tolerance: float,
) -> Optional[Tuple[float, Tuple[float, float]]]:
    x1, y1 = p1
    x2, y2 = p2
    x3, y3 = q1
    x4, y4 = q2

    r = (x2 - x1, y2 - y1)
    s = (x4 - x3, y4 - y3)
    denom = r[0] * s[1] - r[1] * s[0]
    tol = max(tolerance, 1e-9)
    if abs(denom) <= tol:
        return None

    qmp = (x3 - x1, y3 - y1)
    t = (qmp[0] * s[1] - qmp[1] * s[0]) / denom
    u = (qmp[0] * r[1] - qmp[1] * r[0]) / denom

    if -tol <= t <= 1.0 + tol and -tol <= u <= 1.0 + tol:
        intersection = (x1 + t * r[0], y1 + t * r[1])
        return t, intersection
    return None


def _segment_polygon_intersections(
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    edges: List[Tuple[Tuple[float, float], Tuple[float, float]]],
    tolerance: float,
) -> List[Tuple[float, float]]:
    intersections: List[Tuple[float, Tuple[float, float]]] = []
    for edge_start, edge_end in edges:
        result = _segment_intersection(p1, p2, edge_start, edge_end, tolerance)
        if result is not None:
            intersections.append(result)
    intersections.sort(key=lambda item: item[0])
    unique: List[Tuple[float, float]] = []
    for _, point in intersections:
        if not unique or _point_distance(unique[-1], point) > tolerance:
            unique.append(point)
    return unique


def _clip_samples_to_frame(
    points: List[Tuple[float, float]],
    frame: ReferenceFrame,
    tolerance: float,
) -> List[List[Tuple[float, float]]]:
    if len(points) < 2:
        return []
    tol = max(tolerance, 1e-6)
    edges = _compute_frame_edges(frame)
    segments: List[List[Tuple[float, float]]] = []
    prev_point = points[0]
    prev_inside = _point_inside_frame(frame, prev_point[0], prev_point[1], tolerance)
    current_segment: List[Tuple[float, float]] = []
    if prev_inside:
        current_segment.append(prev_point)

    for point in points[1:]:
        curr_inside = _point_inside_frame(frame, point[0], point[1], tolerance)
        intersections = _segment_polygon_intersections(prev_point, point, edges, tol)

        if prev_inside and curr_inside:
            if not current_segment:
                current_segment.append(prev_point)
            for intersection in intersections:
                if _point_distance(current_segment[-1], intersection) > tol:
                    current_segment.append(intersection)
            if _point_distance(current_segment[-1], point) > tol:
                current_segment.append(point)
        elif prev_inside and not curr_inside:
            if not current_segment:
                current_segment.append(prev_point)
            for intersection in intersections:
                if _point_distance(current_segment[-1], intersection) > tol:
                    current_segment.append(intersection)
            if len(current_segment) >= 2:
                segments.append(_dedupe_points(current_segment, tol))
            current_segment = []
        elif not prev_inside and curr_inside:
            new_segment: List[Tuple[float, float]] = []
            for intersection in intersections:
                if not new_segment or _point_distance(new_segment[-1], intersection) > tol:
                    new_segment.append(intersection)
            new_segment.append(point)
            current_segment = _dedupe_points(new_segment, tol)
        else:
            if len(intersections) >= 2:
                clipped = _dedupe_points([intersections[0], intersections[-1]], tol)
                if len(clipped) >= 2:
                    segments.append(clipped)

        prev_point = point
        prev_inside = curr_inside

    if current_segment and len(current_segment) >= 2:
        segments.append(_dedupe_points(current_segment, tol))

    return segments


def _entity_sample_points_2d(entity: DXFEntity, max_segments: int = 64) -> List[Tuple[float, float]]:
    dxftype = entity.dxftype()
    points: List[Tuple[float, float]] = []

    try:
        if dxftype == "LINE":
            start = entity.dxf.start
            end = entity.dxf.end
            points.extend([(start.x, start.y), (end.x, end.y)])
        elif dxftype == "LWPOLYLINE":
            points.extend([(vertex[0], vertex[1]) for vertex in entity.get_points("xy")])
        elif dxftype == "POLYLINE":
            vertices_attr = getattr(entity, "vertices", None)
            if callable(vertices_attr):
                vertices_iter = vertices_attr()
            else:
                vertices_iter = vertices_attr or []
            for vertex in vertices_iter:
                location = Vec3(getattr(vertex.dxf, "location", Vec3(vertex.dxf.x, vertex.dxf.y, getattr(vertex.dxf, "z", 0.0))))
                points.append((location.x, location.y))
        elif dxftype == "CIRCLE":
            center = Vec3(entity.dxf.center)
            radius = float(entity.dxf.radius)
            angles = np.linspace(0.0, 2.0 * math.pi, max(16, max_segments // 4), endpoint=False)
            for angle in angles:
                points.append(
                    (
                        center.x + radius * math.cos(angle),
                        center.y + radius * math.sin(angle),
                    )
                )
        elif dxftype == "ARC":
            center = Vec3(entity.dxf.center)
            radius = float(entity.dxf.radius)
            start = math.radians(float(entity.dxf.start_angle))
            end = math.radians(float(entity.dxf.end_angle))
            if end < start:
                end += 2.0 * math.pi
            angles = np.linspace(start, end, max(16, max_segments // 4))
            for angle in angles:
                points.append(
                    (
                        center.x + radius * math.cos(angle),
                        center.y + radius * math.sin(angle),
                    )
                )
        elif dxftype == "INSERT":
            try:
                virtuals = list(entity.virtual_entities())
            except Exception:
                virtuals = []
            for virtual in virtuals:
                points.extend(_entity_sample_points_2d(virtual, max_segments=max_segments // 2 or 8))
                try:
                    virtual.destroy()
                except Exception:
                    pass
    except Exception:
        points = []

    if not points:
        bbox = _basic_entity_bbox(entity)
        if bbox:
            min_x, min_y = bbox["min"]
            max_x, max_y = bbox["max"]
            mid_x = (min_x + max_x) * 0.5
            mid_y = (min_y + max_y) * 0.5
            points.extend(
                [
                    (min_x, min_y),
                    (min_x, max_y),
                    (max_x, min_y),
                    (max_x, max_y),
                    (mid_x, mid_y),
                ]
            )
    return points


def _extract_common_dxfattribs(entity: DXFEntity) -> Dict[str, object]:
    attrs: Dict[str, object] = {}
    layer = getattr(entity.dxf, "layer", None) or "0"
    attrs["layer"] = layer
    for attr_name in ("color", "linetype", "lineweight", "linetype_scale", "true_color", "transparency"):
        value = getattr(entity.dxf, attr_name, None)
        if value not in (None, ""):
            attrs[attr_name] = value
    return attrs


def _spawn_segments(
    entity: DXFEntity,
    segments: List[List[Tuple[float, float]]],
    doc,
    tolerance: float,
) -> List[DXFEntity]:
    if not segments:
        return []

    attrs = _extract_common_dxfattribs(entity)
    tol = max(tolerance, 1e-6)
    created: List[DXFEntity] = []

    for segment in segments:
        cleaned = _dedupe_points(segment, tol)
        if len(cleaned) < 2:
            continue
        if len(cleaned) == 2 and _point_distance(cleaned[0], cleaned[1]) > tol:
            line = factory.new("LINE", dxfattribs=dict(attrs), doc=doc)
            line.dxf.start = (cleaned[0][0], cleaned[0][1], 0.0)
            line.dxf.end = (cleaned[1][0], cleaned[1][1], 0.0)
            created.append(line)
        else:
            points2d = [(pt[0], pt[1]) for pt in cleaned]
            poly = factory.new("LWPOLYLINE", dxfattribs=dict(attrs), doc=doc)
            poly.set_points(points2d, format="xy")
            created.append(poly)
    return created


def _clip_entity(
    entity: DXFEntity,
    frame: ReferenceFrame,
    tolerance: float,
    doc,
) -> List[DXFEntity]:
    samples = _entity_sample_points_2d(entity)
    if not samples:
        return []

    inside_flags = [_point_inside_frame(frame, pt[0], pt[1], tolerance) for pt in samples]
    inside_any = any(inside_flags)
    dxftype = entity.dxftype()

    if not inside_any:
        return []

    inside_all = all(inside_flags)
    geometric_types = {"LINE", "LWPOLYLINE", "POLYLINE", "CIRCLE", "ARC"}

    if dxftype in geometric_types:
        if inside_all:
            clone = entity.copy()
            return [clone]

        segments = _clip_samples_to_frame(samples, frame, tolerance)
        created = _spawn_segments(entity, segments, doc, tolerance)
        if created:
            return created
        clone = entity.copy()
        return [clone]

    if inside_all:
        clone = entity.copy()
        return [clone]

    return []


def _entity_matches_frame(entity: DXFEntity, frame: ReferenceFrame, tolerance: float) -> bool:
    layer_name = getattr(entity.dxf, "layer", "")
    frame_layer_upper = (frame.layer or "").upper()
    tol = max(tolerance, 1e-6)
    if frame_layer_upper and layer_name.upper() != frame_layer_upper:
        return False
    dxftype = entity.dxftype()
    if frame.shape == "circle" and dxftype == "CIRCLE":
        try:
            center_vec = Vec3(entity.dxf.center)
            radius_value = float(entity.dxf.radius)
        except Exception:
            return False
        return (
            math.isclose(radius_value, frame.radius, abs_tol=tol, rel_tol=0.0)
            and math.hypot(center_vec.x - frame.center[0], center_vec.y - frame.center[1]) <= tol
        )
    if frame.polygon and dxftype in {"LWPOLYLINE", "POLYLINE"}:
        try:
            if dxftype == "LWPOLYLINE":
                pts = [(p[0], p[1]) for p in entity.get_points("xy")]
            else:
                pts = []
                for vertex in entity.vertices():
                    location = Vec3(getattr(vertex.dxf, "location", (vertex.dxf.x, vertex.dxf.y, getattr(vertex.dxf, "z", 0.0))))
                    pts.append((location.x, location.y))
        except Exception:
            pts = []
        pts = [(round(px, 6), round(py, 6)) for px, py in pts]
        reference_pts = [(round(px, 6), round(py, 6)) for px, py in frame.polygon]
        if pts and pts[0] == pts[-1]:
            pts = pts[:-1]
        if reference_pts and reference_pts[0] == reference_pts[-1]:
            reference_pts = reference_pts[:-1]
        if len(pts) == len(reference_pts) and all(
            math.isclose(px, qx, abs_tol=tol) and math.isclose(py, qy, abs_tol=tol)
            for (px, py), (qx, qy) in zip(pts, reference_pts)
        ):
            return True
    bbox = _basic_entity_bbox(entity)
    if bbox is None:
        return False
    min_x, min_y = bbox["min"]
    max_x, max_y = bbox["max"]
    frame_min_x, frame_min_y = frame.bbox["min"]
    frame_max_x, frame_max_y = frame.bbox["max"]
    return (
        abs(min_x - frame_min_x) <= tol
        and abs(min_y - frame_min_y) <= tol
        and abs(max_x - frame_max_x) <= tol
        and abs(max_y - frame_max_y) <= tol
    )


def _build_unique_output_path(base_path: Path, suffix: str) -> Path:
    suffix = suffix or ""
    stem = base_path.stem
    ext = base_path.suffix
    if suffix:
        candidate_name = f"{stem}{suffix}{ext}"
    else:
        candidate_name = base_path.name
    candidate = base_path.with_name(candidate_name)
    counter = 1
    while candidate.exists():
        if suffix:
            candidate_name = f"{stem}{suffix}({counter}){ext}"
        else:
            candidate_name = f"{stem}({counter}){ext}"
        candidate = base_path.with_name(candidate_name)
        counter += 1
    return candidate


def process_file(
    input_path: Path,
    output_path: Path,
    report_path: Path,
    config: CleaningConfig,
) -> Dict[str, object]:
    start_time = time.perf_counter()
    try:
        doc = ezdxf.readfile(str(input_path))
    except Exception as exc:
        logger.exception("Unable to read %s: %s", input_path.name, exc)
        return {
            "file": input_path.name,
            "input": str(input_path),
            "output": None,
            "error": str(exc),
        }

    modelspace = doc.modelspace()
    
    # Lister tous les calques disponibles pour le debug
    all_layers = set()
    for entity in modelspace:
        layer_name = getattr(entity.dxf, "layer", "")
        if layer_name:
            all_layers.add(layer_name.upper())
    if all_layers:
        logger.info("%s: Available layers: %s", input_path.name, sorted(all_layers))
    
    # Détecter le cadre PR (calque RP ou PR)
    frame = _detect_frame_in_modelspace(modelspace, config.frame_layer_pattern)
    
    # Si le pattern "RP" ne fonctionne pas, essayer "PR"
    if not frame and config.frame_layer_pattern.upper() == "RP":
        logger.info("%s: Trying alternative pattern 'PR'", input_path.name)
        frame = _detect_frame_in_modelspace(modelspace, "PR")
    
    # Si le pattern "PR" ne fonctionne pas, essayer "RP"
    if not frame and config.frame_layer_pattern.upper() == "PR":
        logger.info("%s: Trying alternative pattern 'RP'", input_path.name)
        frame = _detect_frame_in_modelspace(modelspace, "RP")
    
    if not frame:
        logger.warning("%s: No frame found with pattern '%s'. Available layers: %s", 
                      input_path.name, config.frame_layer_pattern, sorted(all_layers))
        return {
            "file": input_path.name,
            "input": str(input_path),
            "output": None,
            "error": f"No frame found with pattern '{config.frame_layer_pattern}'. Available layers: {sorted(all_layers)}",
        }
    
    logger.info(
        "%s: Frame detected shape=%s layer=%s bbox=(%.3f, %.3f)-(%.3f, %.3f)",
        input_path.name,
        frame.shape,
        frame.layer,
        frame.bbox["min"][0],
        frame.bbox["min"][1],
        frame.bbox["max"][0],
        frame.bbox["max"][1],
    )

    # Sélectionner toutes les entités sauf celles du cadre PR
    entities_to_group: List[DXFEntity] = []
    frame_entities: List[DXFEntity] = []
    
    for entity in list(modelspace):
        if _entity_matches_frame(entity, frame, config.tolerance):
            frame_entities.append(entity)
        else:
            entities_to_group.append(entity)

    logger.info(
        "%s: Selected %d entities to group (excluding %d frame entities)",
        input_path.name,
        len(entities_to_group),
        len(frame_entities),
    )

    if not entities_to_group:
        logger.warning("%s: No entities to group", input_path.name)
        return {
            "file": input_path.name,
            "input": str(input_path),
            "output": None,
            "error": "No entities to group",
        }

    # Créer un bloc temporaire pour grouper TOUTES les entités (sans suppression)
    block_name = f"TEMP_GROUP_{uuid.uuid4().hex[:8].upper()}"
    block = doc.blocks.new(block_name)
    
    # Copier toutes les entités dans le bloc (sans modification)
    kept_count = 0
    entities_by_type: Dict[str, Dict[str, int]] = defaultdict(lambda: {"moved": 0})
    
    for entity in entities_to_group:
        try:
            # Copier l'entité dans le bloc (sans modification)
            entity_copy = entity.copy()
            block.add_entity(entity_copy)
            kept_count += 1
            dxftype = entity.dxftype()
            entities_by_type[dxftype]["moved"] = entities_by_type[dxftype].get("moved", 0) + 1
        except Exception as exc:
            logger.warning("%s: Error copying entity %s: %s", input_path.name, entity.dxftype(), exc)

    # Supprimer les entités originales du modelspace (elles sont maintenant dans le bloc)
    for entity in entities_to_group:
        try:
            modelspace.delete_entity(entity)
        except Exception:
            try:
                entity.destroy()
            except Exception:
                pass

    # Insérer le bloc dans le modelspace à l'origine
    insert = modelspace.add_blockref(block_name, (0.0, 0.0))
    logger.info("%s: Created group block '%s' with %d entities", input_path.name, block_name, kept_count)

    # Appliquer XCLIP sur le bloc INSERT avec le cadre PR comme rectangle de clipping
    # Le rectangle doit être exactement au même emplacement que le cadre PR
    try:
        # Obtenir les coordonnées exactes du rectangle PR
        min_x, min_y = frame.bbox["min"]
        max_x, max_y = frame.bbox["max"]
        
        # Créer un rectangle exactement aligné avec le cadre PR
        # Ordre important : sens horaire depuis le coin bas-gauche
        clip_points_2d = [
            (min_x, min_y),  # Bas-gauche
            (max_x, min_y),  # Bas-droite
            (max_x, max_y),  # Haut-droite
            (min_x, max_y),  # Haut-gauche
        ]
        
        logger.info(
            "%s: XCLIP rectangle: (%.3f, %.3f) to (%.3f, %.3f)",
            input_path.name,
            min_x, min_y, max_x, max_y,
        )
        
        # Créer XCLIP via extension dictionary avec le format DXF correct
        try:
            # Créer l'extension dictionary si elle n'existe pas
            ext_dict_handle = getattr(insert.dxf, 'extension_dict', None)
            if not ext_dict_handle:
                xdict = doc.objects.new_extension_dict()
                insert.dxf.extension_dict = xdict.dxf.handle
            else:
                xdict = doc.objects.get(ext_dict_handle)
            
            # Créer un dictionnaire interne pour ACAD_FILTER
            # Structure: Extension Dict -> ACAD_FILTER -> DICTIONARY -> ACAD_FILTER -> XRECORD
            if "ACAD_FILTER" not in xdict:
                # Créer le dictionnaire intermédiaire
                filter_dict = factory.new('DICTIONARY', dxfattribs={}, doc=doc)
                filter_dict.dxf.owner = xdict.dxf.handle
                doc.objects.add(filter_dict)
                xdict.add("ACAD_FILTER", filter_dict.dxf.handle)
            
            # Récupérer le dictionnaire ACAD_FILTER
            filter_dict_handle = xdict["ACAD_FILTER"]
            filter_dict = doc.objects.get(filter_dict_handle)
            
            # Créer le XRECORD dans le dictionnaire ACAD_FILTER
            if "ACAD_FILTER" not in filter_dict:
                # Créer le XRECORD avec les tags XCLIP
                xrecord = factory.new('XRECORD', dxfattribs={'name': 'ACAD_FILTER'}, doc=doc)
                xrecord.dxf.owner = filter_dict.dxf.handle
                doc.objects.add(xrecord)
                
                # Structure XCLIP selon la spécification DXF :
                # Tag 90: Version (0)
                # Tag 90: Nombre de points (4 pour rectangle)
                # Tags 10, 20, 30: Point 1 (x, y, z)
                # Tags 10, 20, 30: Point 2 (x, y, z)
                # Tags 10, 20, 30: Point 3 (x, y, z)
                # Tags 10, 20, 30: Point 4 (x, y, z)
                # Tag 90: Invert flag (0 = clip outside, 1 = clip inside)
                # Tag 70: Boundary type (1 = rectangle, 2 = polyline)
                
                tags = []
                tags.append((90, 0))  # Version
                tags.append((90, 4))  # Nombre de points (4 pour rectangle)
                
                # Points du rectangle dans l'ordre (sens horaire depuis bas-gauche)
                for x, y in clip_points_2d:
                    tags.append((10, float(x)))  # X
                    tags.append((20, float(y)))  # Y
                    tags.append((30, 0.0))       # Z
                
                tags.append((90, 0))  # Invert flag: 0 = clip outside (normal)
                tags.append((70, 1))  # Boundary type: 1 = rectangle
                
                xrecord.tags = tags
                
                # Ajouter le XRECORD au dictionnaire ACAD_FILTER
                filter_dict.add("ACAD_FILTER", xrecord.dxf.handle)
                
                logger.info(
                    "%s: Applied XCLIP rectangle to block '%s' at (%.3f,%.3f)-(%.3f,%.3f)",
                    input_path.name, block_name, min_x, min_y, max_x, max_y
                )
            else:
                logger.info("%s: XCLIP already exists for block '%s'", input_path.name, block_name)
        except Exception as manual_exc:
            logger.warning("%s: Could not apply XCLIP: %s", input_path.name, manual_exc)
            import traceback
            logger.debug("%s: XCLIP error traceback: %s", input_path.name, traceback.format_exc())
    except Exception as exc:
        logger.warning("%s: Error applying XCLIP: %s", input_path.name, exc)
        import traceback
        logger.debug("%s: XCLIP error traceback: %s", input_path.name, traceback.format_exc())
    
    # Définir XCLIPFRAME = 1 pour afficher le cadre de découpe (pour contrôle)
    try:
        # XCLIPFRAME est une variable système dans le header DXF
        if hasattr(doc.header, '$XCLIPFRAME'):
            doc.header['$XCLIPFRAME'] = 1
            logger.info("%s: Set XCLIPFRAME=1 to display clip boundary", input_path.name)
    except Exception as exc:
        logger.debug("%s: Could not set XCLIPFRAME: %s", input_path.name, exc)

    # Sauvegarder le fichier
    final_output_path = _build_unique_output_path(output_path, config.output_suffix)
    logger.info("%s: output -> %s", input_path.name, final_output_path)

    save_t0 = time.perf_counter()
    doc.saveas(str(final_output_path))
    save_t1 = time.perf_counter()
    save_duration = save_t1 - save_t0
    total_duration = save_t1 - start_time

    logger.info(
        "%s: entities grouped=%d (moved to block)",
        input_path.name,
        kept_count,
    )
    logger.info(
        "%s: processed in %.3fs (save=%.3fs)",
        input_path.name,
        total_duration,
        save_duration,
    )

    summary = {
        "file": input_path.name,
        "input": str(input_path),
        "output": str(final_output_path),
        "frame": {
            "shape": frame.shape,
            "layer": frame.layer,
            "bbox": frame.bbox,
        },
        "entities_grouped": int(kept_count),
        "group_block": block_name if kept_count > 0 else None,
        "entities_by_type": {etype: dict(stats) for etype, stats in entities_by_type.items()},
        "durations": {
            "save": save_duration,
            "total": total_duration,
        },
    }

    with report_path.open("w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)

    return summary


def iter_dxf_files(directory: Path) -> Iterable[Path]:
    return sorted(directory.glob("*.dxf"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean DXF files by clipping to frame PR.")
    parser.add_argument(
        "--in-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "data" / "in",
        help="Directory containing input DXF files (default: backend/data/in)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "data" / "out",
        help="Directory to store cleaned DXF files (default: backend/data/out)",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "data" / "reports",
        help="Directory to store JSON summaries (default: backend/data/reports)",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args()

    setup_logging(verbose=args.verbose)

    config_path = Path(__file__).resolve().parent.parent / "config.yaml"
    config = load_cleaning_config(config_path)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    args.report_dir.mkdir(parents=True, exist_ok=True)

    dxf_files = list(iter_dxf_files(args.in_dir))
    if not dxf_files:
        logger.warning("No DXF files found in %s", args.in_dir)
        return

    for file_path in dxf_files:
        output_path = args.out_dir / file_path.name
        report_path = args.report_dir / f"{file_path.stem}.json"
        process_file(file_path, output_path, report_path, config)


if __name__ == "__main__":
    main()

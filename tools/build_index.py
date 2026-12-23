#!/usr/bin/env python3
"""
Índice de Lima para JustRoutes, a partir de un extracto de OpenStreetMap (.osm.pbf).

Genera, en la carpeta de salida:
  data/meta.json                  fecha de los datos y conteos
  data/venues.json                centros comerciales, galerías, mercados, supermercados y estaciones con nombre
  data/houses/<distrito>.json     números de casa por calle: {"Avenida X": [["737", lat, lng], ...]}

Cada punto lleva el distrito en que cae (por su polígono en OSM, admin_level=8), no el que diga la etiqueta.
Son datos reales de OSM: el script no inventa ni estima ninguna coordenada.

Uso: python tools/build_index.py lima.osm.pbf salida/
"""
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone

import osmium
from shapely import wkb as shp_wkb
from shapely.geometry import Point
from shapely.strtree import STRtree

# Lima Metropolitana + Callao (igual que LIMA_BOUNDS en la app)
SOUTH, NORTH, WEST, EAST = -12.55, -11.55, -77.25, -76.6

VENUE_TAGS = {
    ('shop', 'mall'), ('shop', 'department_store'), ('shop', 'supermarket'), ('amenity', 'marketplace'),
    ('building', 'retail'), ('building', 'commercial'), ('landuse', 'retail'),
    ('amenity', 'bus_station'), ('public_transport', 'station'), ('railway', 'station'),
}


def slug(name: str) -> str:
    s = unicodedata.normalize('NFD', name).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-')


def in_lima(lat: float, lng: float) -> bool:
    return SOUTH <= lat <= NORTH and WEST <= lng <= EAST


def venue_kind(tags) -> str | None:
    for k, v in VENUE_TAGS:
        if tags.get(k) == v:
            return f'{k}={v}'
    return None


def main(src: str, out: str) -> None:
    wkbf = osmium.geom.WKBFactory()

    # 1) Distritos (admin_level=8) como polígonos
    districts = []
    for obj in osmium.FileProcessor(src).with_areas(osmium.filter.TagFilter(('boundary', 'administrative'))):
        if obj.is_area() and obj.tags.get('boundary') == 'administrative' and obj.tags.get('admin_level') == '8' and obj.tags.get('name'):
            try:
                poly = shp_wkb.loads(bytes.fromhex(wkbf.create_multipolygon(obj)))
            except Exception:
                continue
            districts.append((obj.tags.get('name'), poly))
    tree = STRtree([p for _, p in districts]) if districts else None
    print(f'distritos: {len(districts)}', file=sys.stderr)

    def district_of(lat: float, lng: float) -> str | None:
        if not tree:
            return None
        pt = Point(lng, lat)
        for i in tree.query(pt):
            if districts[i][1].covers(pt):
                return districts[i][0]
        return None

    # 2) Casas con número y lugares con nombre (nodos, vías cerradas y relaciones como áreas)
    houses: dict[str, dict[str, list]] = {}
    venues = []
    seen_venues = set()

    def point_of(obj):
        if isinstance(obj, osmium.osm.Node):
            return (obj.location.lat, obj.location.lon) if obj.location.valid() else None
        if obj.is_area():
            try:
                c = shp_wkb.loads(bytes.fromhex(wkbf.create_multipolygon(obj))).representative_point()
                return (c.y, c.x)
            except Exception:
                return None
        return None

    fp = (
        osmium.FileProcessor(src)
        .with_areas()
        .with_filter(osmium.filter.EmptyTagFilter())
    )
    for obj in fp:
        # Las vías cerradas también llegan como área; se usa solo el área para no duplicar
        if isinstance(obj, (osmium.osm.Way, osmium.osm.Relation)):
            continue
        tags = obj.tags
        number = tags.get('addr:housenumber')
        street = tags.get('addr:street')
        kind = venue_kind(tags)
        name = tags.get('name')
        if not ((number and street) or (kind and name)):
            continue
        p = point_of(obj)
        if not p or not in_lima(*p):
            continue
        lat, lng = round(p[0], 6), round(p[1], 6)
        d = district_of(lat, lng)
        if number and street:
            houses.setdefault(d or 'sin-distrito', {}).setdefault(street, []).append([number, lat, lng])
        if kind and name:
            key = (name, round(lat, 3), round(lng, 3))
            if key not in seen_venues:
                seen_venues.add(key)
                venues.append([name, d, lat, lng, kind])

    os.makedirs(os.path.join(out, 'data', 'houses'), exist_ok=True)
    total_houses = 0
    files = {}
    for d, streets in sorted(houses.items(), key=lambda x: x[0] or ''):
        for lst in streets.values():
            lst.sort(key=lambda h: (int(re.match(r'\d+', h[0]).group()) if re.match(r'\d+', h[0]) else 0, h[0]))
        n = sum(len(v) for v in streets.values())
        total_houses += n
        fname = f'{slug(d)}.json'
        files[d] = {'file': fname, 'houses': n, 'streets': len(streets)}
        with open(os.path.join(out, 'data', 'houses', fname), 'w', encoding='utf-8') as f:
            json.dump(streets, f, ensure_ascii=False, separators=(',', ':'))
    venues.sort(key=lambda v: (v[1] or '', v[0]))
    with open(os.path.join(out, 'data', 'venues.json'), 'w', encoding='utf-8') as f:
        json.dump(venues, f, ensure_ascii=False, separators=(',', ':'))

    header = osmium.io.Reader(src, osmium.osm.osm_entity_bits.NOTHING).header() if hasattr(osmium, 'io') else None
    stamp = header.get('osmosis_replication_timestamp') if header else None
    meta = {
        'generated': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'osmTimestamp': stamp,
        'districts': files,
        'houses': total_houses,
        'venues': len(venues),
        'source': 'OpenStreetMap contributors (ODbL)',
    }
    with open(os.path.join(out, 'data', 'meta.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    print(f'casas: {total_houses} en {len(files)} distritos · lugares: {len(venues)}', file=sys.stderr)


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('uso: build_index.py entrada.osm.pbf carpeta_salida')
    main(sys.argv[1], sys.argv[2])

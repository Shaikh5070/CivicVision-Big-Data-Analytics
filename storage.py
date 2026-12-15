"""SQLite storage for CivicVision; migrations preserve previous local data."""
from __future__ import annotations

import csv
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import io
import math
import os
from pathlib import Path
import sqlite3
import uuid

from photo_review import location_conflict, sha256_photo

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv('CIVIC_DATA_DIR', ROOT / 'data')).resolve()
DB_PATH = DATA_DIR / 'civicvision.sqlite3'
UPLOAD_DIR = Path(os.getenv('CIVIC_UPLOAD_DIR', ROOT / 'uploads')).resolve()
CATEGORIES = ('pothole', 'garbage', 'sewer')
STATUSES = ('open', 'in_progress', 'resolved')
FIELDS = ('id', 'category', 'description', 'city', 'ward', 'latitude', 'longitude',
          'photo', 'detection_source', 'confidence', 'priority', 'status',
          'duplicate_of', 'after_photo', 'created_at', 'updated_at', 'resolved_at', 'is_demo', 'ward_number', 'ward_source', 'pincode')


@contextmanager
def connection():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA busy_timeout=5000')
        with con:
            yield con
    finally:
        con.close()


def init_db(upload_dir=None):
    with connection() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS reports (
          id TEXT PRIMARY KEY,
          category TEXT NOT NULL CHECK(category IN ('pothole','garbage','sewer')),
          description TEXT NOT NULL DEFAULT '', city TEXT NOT NULL,
          ward TEXT NOT NULL DEFAULT '', latitude REAL, longitude REAL,
          photo TEXT, detection_source TEXT NOT NULL DEFAULT 'manual', confidence REAL,
          priority TEXT NOT NULL DEFAULT 'medium',
          status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','in_progress','resolved')),
          duplicate_of TEXT, after_photo TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL, resolved_at TEXT,
          is_demo INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS ix_reports_cat_status ON reports(category,status);
        CREATE INDEX IF NOT EXISTS ix_reports_city_ward ON reports(city,ward);
        CREATE INDEX IF NOT EXISTS ix_reports_created ON reports(created_at);
        CREATE INDEX IF NOT EXISTS ix_reports_geo ON reports(latitude,longitude);
        CREATE TABLE IF NOT EXISTS report_evidence (
          id TEXT PRIMARY KEY,
          report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
          photo TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_evidence_report ON report_evidence(report_id);
        ''')
        # Additive migration: old reports and any legacy landmark column remain untouched.
        for table in ('reports', 'report_evidence'):
            columns = {r['name'] for r in con.execute(f'PRAGMA table_info({table})')}
            if 'photo_sha256' not in columns:
                con.execute(f'ALTER TABLE {table} ADD COLUMN photo_sha256 TEXT')
        con.execute('CREATE INDEX IF NOT EXISTS ix_reports_photo_sha256 ON reports(photo_sha256)')
        con.execute('CREATE INDEX IF NOT EXISTS ix_evidence_photo_sha256 ON report_evidence(photo_sha256)')
        # Separate official municipal ward *number* from legacy ward=locality.
        # Additive migration: does not delete or rewrite existing reports.
        report_columns = {r['name'] for r in con.execute('PRAGMA table_info(reports)')}
        if 'ward_number' not in report_columns:
            con.execute('ALTER TABLE reports ADD COLUMN ward_number TEXT')
        if 'ward_source' not in report_columns:
            con.execute('ALTER TABLE reports ADD COLUMN ward_source TEXT')
        # Optional postal PIN is independent of municipal ward and locality.
        # This migration preserves all existing rows.
        if 'pincode' not in {r['name'] for r in con.execute('PRAGMA table_info(reports)')}:
            con.execute('ALTER TABLE reports ADD COLUMN pincode TEXT')
        # Recover hashes of previously uploaded photos, even when the filenames differ.
        # Keep empty hashes on missing files; no synthetic issue is used for review.
        uploads = Path(upload_dir) if upload_dir is not None else UPLOAD_DIR
        for table in ('reports', 'report_evidence'):
            where = 'photo_sha256 IS NULL AND photo IS NOT NULL'
            if table == 'reports':
                where += ' AND is_demo=0'
            for record in con.execute(f'SELECT id,photo FROM {table} WHERE {where}'):
                name = record['photo']
                if not name or Path(name).name != name:
                    continue
                file_path = uploads / name
                if file_path.is_file():
                    con.execute(f'UPDATE {table} SET photo_sha256=? WHERE id=?',
                                (sha256_photo(file_path.read_bytes()), record['id']))


def haversine_m(a_lat, a_lon, b_lat, b_lon):
    lat1, lat2 = math.radians(a_lat), math.radians(b_lat)
    dlat = lat2 - lat1
    dlon = math.radians(b_lon-a_lon)
    a = math.sin(dlat/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2
    return 6371000*2*math.atan2(math.sqrt(a), math.sqrt(max(0, 1-a)))


def _public_row(row):
    result = dict(row)
    result.pop('photo_sha256', None)
    return result


def find_possible_matches(category, city, ward='', latitude=None, longitude=None, limit=5):
    from location_matching import location_candidates
    if category not in CATEGORIES or not city or not str(city).strip():
        return []
    with connection() as con:
        rows = [dict(r) for r in con.execute('''
          SELECT * FROM reports WHERE category=? AND status!='resolved' AND is_demo=0
          ORDER BY created_at DESC''', (category,))]
    return location_candidates(rows, category=category, city=city, ward=ward,
                               latitude=latitude, longitude=longitude, limit=limit)


def _all_photos_by_hash(con):
    """A hash may belong to one report's main image or attached evidence."""
    groups = {}
    cols = 'id,category,city,ward,latitude,longitude,photo,status,created_at,photo_sha256'
    for r in con.execute(f'SELECT {cols} FROM reports WHERE is_demo=0 AND photo_sha256 IS NOT NULL'):
        case = dict(r)
        groups.setdefault(case['photo_sha256'], {})[case['id']] = case
    for r in con.execute('''
        SELECT e.photo_sha256, r.id,r.category,r.city,r.ward,r.latitude,r.longitude,
               r.photo,r.status,r.created_at
        FROM report_evidence e JOIN reports r ON r.id=e.report_id
        WHERE r.is_demo=0 AND e.photo_sha256 IS NOT NULL'''):
        case = dict(r)
        groups.setdefault(case['photo_sha256'], {})[case['id']] = case
    return groups


def _photo_conflict_counts(con):
    """Batch compute warnings, avoiding SQL queries for each dashboard row."""
    conflicts = {}
    for group in _all_photos_by_hash(con).values():
        cases = list(group.values())
        for i, first in enumerate(cases):
            for second in cases[i+1:]:
                if location_conflict(first, second):
                    conflicts.setdefault(first['id'], set()).add(second['id'])
                    conflicts.setdefault(second['id'], set()).add(first['id'])
    return {report_id: len(others) for report_id, others in conflicts.items()}


def find_photo_conflicts(photo_sha256, city, ward='', latitude=None,
                         longitude=None, exclude_report_id=None, limit=5):
    """Find an identical image previously linked to a *different location*.

    A conflict is an advisory review signal, never a confirmed fake report or
    a reason to automatically merge or reject an incident.
    """
    if not photo_sha256:
        return []
    new_location = dict(city=city, ward=ward, latitude=latitude, longitude=longitude)
    with connection() as con:
        rows = [dict(r) for r in con.execute('''
          SELECT r.id,r.category,r.city,r.ward,r.latitude,r.longitude,
                 r.photo,r.status,r.created_at FROM reports r
          WHERE r.is_demo=0 AND (
            r.photo_sha256=? OR EXISTS (
              SELECT 1 FROM report_evidence e
              WHERE e.report_id=r.id AND e.photo_sha256=?))
          ORDER BY r.created_at DESC''', (photo_sha256, photo_sha256))]
    results = []
    for case in rows:
        if case['id'] == exclude_report_id:
            continue
        reason = location_conflict(new_location, case)
        if reason:
            results.append({key: case[key] for key in
                            ('id','category','city','ward','photo','status','created_at')}
                           | {'reason': reason})
    return results[:max(1, min(int(limit), 10))]


def create_report(data):
    if data['category'] not in CATEGORIES:
        raise ValueError('Invalid category')
    now = datetime.now(timezone.utc).isoformat()
    record = {
        'id':str(uuid.uuid4()), 'category':data['category'],
        'description':data.get('description',''), 'city':data['city'],
        'ward':data.get('ward',''), 'latitude':data.get('latitude'),
        'longitude':data.get('longitude'), 'photo':data.get('photo'),
        'detection_source':data.get('detection_source','manual'),
        'confidence':data.get('confidence'),
        'priority':data.get('priority') or ('high' if data['category']=='sewer' else 'medium'),
        'status':'open', 'duplicate_of':None, 'after_photo':None,
        'created_at':now, 'updated_at':now, 'resolved_at':None,
        'is_demo':int(data.get('is_demo',0)), 'photo_sha256':data.get('photo_sha256'),
        'ward_number':data.get('ward_number'), 'ward_source':data.get('ward_source'),
        'pincode':data.get('pincode'),
    }
    with connection() as con:
        cols = ','.join(record)
        con.execute(f'INSERT INTO reports ({cols}) VALUES ({",".join("?" for _ in record)})',
                    tuple(record.values()))
    return _public_row(record)


def add_evidence(report_id, photo, note='', photo_sha256=None):
    now = datetime.now(timezone.utc).isoformat()
    with connection() as con:
        row = con.execute('SELECT id,status,is_demo FROM reports WHERE id=?',(report_id,)).fetchone()
        if row is None:
            raise LookupError('Report not found')
        if row['is_demo']:
            raise ValueError('Cannot attach evidence to a synthetic demonstration report')
        if row['status']=='resolved':
            raise ValueError('This issue is resolved. File a new incident if it has returned.')
        record = {'id':str(uuid.uuid4()), 'report_id':report_id, 'photo':photo,
                  'note':note, 'created_at':now, 'photo_sha256':photo_sha256}
        con.execute('''INSERT INTO report_evidence(id,report_id,photo,note,created_at,photo_sha256)
                       VALUES(:id,:report_id,:photo,:note,:created_at,:photo_sha256)''', record)
        con.execute('UPDATE reports SET updated_at=? WHERE id=?',(now,report_id))
    return _public_row(record)


def get_evidence(report_id):
    with connection() as con:
        return [_public_row(r) for r in con.execute(
            'SELECT * FROM report_evidence WHERE report_id=? ORDER BY created_at DESC',(report_id,))]


def list_reports(category=None,status=None,city=None,limit=200):
    cond, params = [], []
    for key,val in (('category',category),('status',status),('city',city)):
        if val:
            cond.append(key+'=?');params.append(val)
    where = 'WHERE '+' AND '.join(cond) if cond else ''
    with connection() as con:
        warnings = _photo_conflict_counts(con)
        rows = [dict(r) for r in con.execute('''
            SELECT r.*, (SELECT COUNT(*) FROM report_evidence e WHERE e.report_id=r.id)
            AS evidence_count FROM reports r '''+where+''' ORDER BY created_at DESC LIMIT ?''',
            (*params,min(max(int(limit),1),1000)))]
    for row in rows:
        row['photo_location_conflicts'] = warnings.get(row['id'],0)
    return [_public_row(row) for row in rows]


def get_report(report_id):
    with connection() as con:
        row = con.execute('''SELECT r.*,
            (SELECT COUNT(*) FROM report_evidence e WHERE e.report_id=r.id) AS evidence_count
            FROM reports r WHERE id=?''',(report_id,)).fetchone()
        if row is None:
            return None
        photos = {row['photo_sha256']}
        photos.update(r[0] for r in con.execute('''
          SELECT DISTINCT photo_sha256 FROM report_evidence
          WHERE report_id=? AND photo_sha256 IS NOT NULL''',(report_id,)))
    result = _public_row(row)
    result['evidence'] = get_evidence(report_id)
    conflicts = {}
    for digest in photos:
        for case in find_photo_conflicts(digest, result['city'],result['ward'],
                                         result['latitude'],result['longitude'],
                                         exclude_report_id=report_id,limit=10):
            conflicts[case['id']] = case
    result['photo_conflicts'] = list(conflicts.values())
    result['photo_location_conflicts'] = len(conflicts)
    return result


def update_status(report_id,status,after_photo=None):
    if status not in STATUSES:
        raise ValueError('Invalid status')
    now=datetime.now(timezone.utc).isoformat()
    with connection() as con:
        old=con.execute('SELECT * FROM reports WHERE id=?',(report_id,)).fetchone()
        if not old:return None
        resolved_at=now if status=='resolved' else None
        photo=after_photo if after_photo is not None else old['after_photo']
        con.execute('UPDATE reports SET status=?,after_photo=?,updated_at=?,resolved_at=? WHERE id=?',
                    (status,photo,now,resolved_at,report_id))
    return get_report(report_id)


def stats():
    with connection() as con:
        rows=[dict(r) for r in con.execute('SELECT * FROM reports')]
        evidence_count=con.execute('SELECT COUNT(*) FROM report_evidence').fetchone()[0]
        photo_warnings=_photo_conflict_counts(con)
    today=datetime.now(timezone.utc).date()
    counts=Counter(r['category'] for r in rows)
    statuses=Counter(r['status'] for r in rows)
    wards=Counter((r['city'] or '')+' · '+(r['ward'] or 'Unspecified') for r in rows)
    daily=Counter(r['created_at'][:10] for r in rows)
    return {'total':len(rows),'open':statuses['open'],'in_progress':statuses['in_progress'],
            'resolved':statuses['resolved'],'duplicates':sum(bool(r['duplicate_of']) for r in rows),
            'unique_issues':sum(not r['duplicate_of'] for r in rows),
            'evidence_photos_added':evidence_count,
            'photo_location_conflicts':len(photo_warnings),
            'category':{x:counts[x] for x in CATEGORIES},
            'wards':[{'name':n,'count':v} for n,v in wards.most_common(8)],
            'daily':[{'date':(today-timedelta(days=d)).isoformat(),
                      'count':daily[(today-timedelta(days=d)).isoformat()]}
                     for d in range(13,-1,-1)],
            'demo_count':sum(bool(r['is_demo']) for r in rows)}


def export_csv():
    out=io.StringIO(newline='')
    writer=csv.DictWriter(out,fieldnames=FIELDS)
    writer.writeheader()
    with connection() as con:
        for r in con.execute('SELECT * FROM reports ORDER BY created_at'):
            writer.writerow({col:r[col] if col in r.keys() else '' for col in FIELDS})
    return out.getvalue().encode('utf-8-sig')

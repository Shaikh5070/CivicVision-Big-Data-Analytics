"""CivicVision web app: Python standard library, local-first, no API keys."""
from __future__ import annotations
import json
import mimetypes
import os
import re
import sys
import traceback
import uuid
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE = Path(__file__).resolve().parent
for raw in (BASE / '.env',):
    if raw.exists():
        for line in raw.read_text(encoding='utf8').splitlines():
            if '=' in line and not line.strip().startswith('#'):
                name,val = line.split('=',1)
                os.environ.setdefault(name.strip(), val.strip().strip('"\''))

import storage  # noqa: E402
from ward_lookup import lookup_ward
from pin_ward_support import ward_map, validate_pin, check_pin_location  # added ward number lookup
from photo_review import sha256_photo  # noqa: E402
from analytics.gps_dashboard_data import build_dashboard_payload  # noqa: E402
import detector  # noqa: E402
from report_location_search import search_places, SearchBusyError  # location-picker add-on

STATIC = BASE / 'static'
UPLOADS = Path(os.getenv('CIVIC_UPLOAD_DIR', BASE / 'uploads')).resolve()
MAX_BYTES = 10 * 1024 * 1024
MAX_IMAGE = 8 * 1024 * 1024

class ClientError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def parse_optional_float(raw, minval, maxval, label):
    if raw in ('',None): return None
    try:
        value = float(raw)
    except (ValueError,TypeError):
        raise ClientError(label + ' must be a number')
    if not minval <= value <= maxval:
        raise ClientError(label + ' is outside the valid range')
    return value


def file_format(data):
    if len(data)>MAX_IMAGE:
        raise ClientError('Image must be smaller than 8 MB')
    if data.startswith(b'\xff\xd8\xff'): return '.jpg', 'image/jpeg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'): return '.png','image/png'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP': return '.webp','image/webp'
    raise ClientError('Use a JPG, PNG, or WebP photo')


def save_image(content):
    extension,_ = file_format(content)
    UPLOADS.mkdir(parents=True,exist_ok=True)
    name = uuid.uuid4().hex + extension
    (UPLOADS / name).write_bytes(content)
    return name


def field(form,name,default=''):
    return str(form.get(name,default)).strip()


class Handler(BaseHTTPRequestHandler):
    server_version = 'CivicVision/1.0'

    def send_bytes(self, data, status=200, mime='application/json', headers=None):
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cache-Control','no-store' if mime.startswith('application/json') else 'max-age=3600')
        self.send_header('Referrer-Policy','strict-origin-when-cross-origin')
        if headers:
            for key,val in headers.items(): self.send_header(key,val)
        self.end_headers()
        try: self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError): pass

    def json(self,payload,status=200):
        self.send_bytes(json.dumps(payload,ensure_ascii=False,default=str).encode('utf8'),status)

    def serve_file(self,path,root):
        try:
            path = path.resolve()
            path.relative_to(root.resolve())
            if not path.is_file(): raise FileNotFoundError
        except (FileNotFoundError,ValueError):
            raise ClientError('Not found',404)
        mime = mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
        if mime == 'text/javascript': mime = 'application/javascript'
        self.send_bytes(path.read_bytes(),mime=mime)

    def read_body(self):
        length = int(self.headers.get('Content-Length','0'))
        if length < 1 or length > MAX_BYTES:
            raise ClientError('Request is empty or exceeds 10 MB',413)
        return self.rfile.read(length)

    def read_multipart(self):
        ct = self.headers.get('Content-Type','')
        if not ct.startswith('multipart/form-data') or 'boundary=' not in ct:
            raise ClientError('Expected multipart form data')
        message = BytesParser(policy=policy.default).parsebytes(
            b'Content-Type: '+ct.encode('utf8')+b'\r\nMIME-Version: 1.0\r\n\r\n'+self.read_body())
        if not message.is_multipart():
            raise ClientError('Invalid upload format')
        fields,images = {},{}
        for part in message.iter_parts():
            name = part.get_param('name',header='content-disposition')
            if not name: continue
            blob = part.get_payload(decode=True) or b''
            if part.get_filename() is not None:
                if blob: images[name] = blob
            else:
                if len(blob)>5000: raise ClientError('Form field too large')
                fields[name] = blob.decode('utf8',errors='replace')
        return fields,images

    def read_json(self):
        try: return json.loads(self.read_body().decode('utf8'))
        except (ValueError,UnicodeError): raise ClientError('Invalid JSON')

    def do_GET(self):
        self._dispatch('GET')

    def do_POST(self):
        self._dispatch('POST')

    def _dispatch(self,method):
        try:
            url = urlparse(self.path)
            path = url.path
            if method=='GET':
                if path == '/':
                    # Additive UI: preserve the user's existing frontend files, and
                    # load the GPS dashboard extension after their existing scripts.
                    index = STATIC / 'index.html'
                    if not index.is_file(): raise ClientError('Not found',404)
                    page = index.read_text(encoding='utf-8')
                    extension = ('<link rel="stylesheet" href="/static/gps_dashboard.css">'
                                 '<script defer src="/static/gps_dashboard.js"></script>')
                    if 'gps_dashboard.js' not in page:
                        page, count = re.subn(r'</head\s*>', lambda _: extension + '</head>',
                                              page, count=1, flags=re.IGNORECASE)
                        if not count: raise ClientError('Dashboard HTML head missing',500)
                    return self.send_bytes(page.encode('utf-8'),mime='text/html; charset=utf-8')

                if path.startswith('/static/'):
                    return self.serve_file(STATIC/path[len('/static/'):],STATIC)
                if path.startswith('/uploads/'):
                    return self.serve_file(UPLOADS/path[len('/uploads/'):],UPLOADS)
                if path == '/api/health': return self.json({'ok':True})
                # User-triggered place lookup, separate from reporting/database logic.
                if path == '/api/location-search':
                    query = (parse_qs(url.query).get('q') or [''])[0]
                    try:
                        return self.json(search_places(query))
                    except SearchBusyError as exc:
                        raise ClientError(str(exc), 429)
                    except ValueError as exc:
                        raise ClientError(str(exc), 400)
                    except RuntimeError as exc:
                        raise ClientError(str(exc), 503)
                if path == '/api/google-maps-config':
                    # Only a browser-facing key is returned. Restrict its HTTP referrers
                    # and allowed APIs in Google Cloud Console. Never return .env contents.
                    browser_key = os.getenv('GOOGLE_MAPS_BROWSER_KEY','').strip()
                    return self.json({'configured': bool(browser_key), 'apiKey': browser_key})
                if path == '/api/ward-map':
                    city = (parse_qs(url.query).get('city') or ['Kalaburagi'])[0][:80]
                    return self.json(ward_map(city))
                if path == '/api/pin-ward-check':
                    args = parse_qs(url.query)
                    raw_lat = (args.get('lat') or [None])[0]
                    raw_lon = (args.get('lon') or [None])[0]
                    lat = parse_optional_float(raw_lat,-90,90,'Latitude')
                    lon = parse_optional_float(raw_lon,-180,180,'Longitude')
                    if (lat is None) != (lon is None):
                        raise ClientError('Supply both coordinates or neither')
                    city = (args.get('city') or ['Kalaburagi'])[0][:80]
                    try: pin = validate_pin((args.get('pin') or [''])[0])
                    except ValueError as exc: raise ClientError(str(exc)) from exc
                    lookup = (lookup_ward(lat,lon,city) if lat is not None else
                              {'status':'needs_location','ward_number':None,
                               'message':'Select and confirm a map pin to detect the municipal ward.'})
                    return self.json({'ward':lookup,
                        'pincode':check_pin_location(pin,lat,lon,city)})
                if path == '/api/ward-lookup':
                    args = parse_qs(url.query)
                    raw_lat = (args.get('lat') or [None])[0]
                    raw_lon = (args.get('lon') or [None])[0]
                    lat = parse_optional_float(raw_lat,-90,90,'Latitude')
                    lon = parse_optional_float(raw_lon,-180,180,'Longitude')
                    if lat is None or lon is None:
                        raise ClientError('Provide latitude and longitude')
                    city = (args.get('city') or ['Kalaburagi'])[0][:80]
                    return self.json(lookup_ward(lat,lon,city))
                if path == '/api/model-status': return self.json(detector.model_status())
                if path == '/api/stats': return self.json(storage.stats())
                if path == '/api/analytics/gps':
                    # Read the existing saved analytics JSON. No Spark job or
                    # SQLite write is performed during a page request.
                    return self.json(build_dashboard_payload(BASE / 'analytics' / 'out'))
                detail = re.fullmatch(r'/api/reports/([0-9a-f-]{36})',path)
                if detail:
                    report=storage.get_report(detail.group(1))
                    if not report: raise ClientError('Report not found',404)
                    return self.json({'report':report})
                if path == '/api/reports':
                    q = parse_qs(url.query)
                    def value(key): return (q.get(key) or [None])[0]
                    if value('category') and value('category') not in storage.CATEGORIES:
                        raise ClientError('Invalid category')
                    if value('status') and value('status') not in storage.STATUSES:
                        raise ClientError('Invalid status')
                    return self.json({'reports':storage.list_reports(value('category'),value('status'),value('city'),
                                                  limit=int(value('limit') or 200))})
                if path == '/api/export.csv':
                    return self.send_bytes(storage.export_csv(),mime='text/csv; charset=utf-8',
                                           headers={'Content-Disposition':'attachment; filename="civicvision_reports.csv"'})
                raise ClientError('Not found',404)
            if path == '/api/detect':
                fields,images = self.read_multipart()
                photo = images.get('photo')
                if not photo: raise ClientError('Please select a photo')
                extension,_ = file_format(photo)
                try: result = detector.detect(photo,extension)
                except Exception as exc:
                    if detector.MODE=='manual':
                        return self.json({'mode':'manual','detections':[], 'message':detector.model_status()['message']})
                    raise ClientError('AI detection unavailable: '+str(exc),503)
                return self.json(result)
            if path == '/api/duplicates':
                # Multipart enables a secondary EXACT-photo check. JSON stays
                # supported for older clients without photo data.
                if self.headers.get('Content-Type','').startswith('multipart/form-data'):
                    info, images = self.read_multipart()
                    photo = images.get('photo')
                    if photo: file_format(photo)
                else:
                    info = self.read_json()
                    photo = None
                if not isinstance(info,dict): raise ClientError('Expected JSON object')
                category=field(info,'category')
                city=field(info,'city')
                ward=field(info,'ward')
                if category not in storage.CATEGORIES: raise ClientError('Choose an issue type for duplicate checking')
                if not city or len(city)>80 or len(ward)>80:
                    raise ClientError('Invalid city or locality length')
                lat=parse_optional_float(info.get('latitude'),-90,90,'Latitude')
                lon=parse_optional_float(info.get('longitude'),-180,180,'Longitude')
                if (lat is None)!=(lon is None):raise ClientError('Provide both coordinates or neither')
                matches=storage.find_possible_matches(category,city,ward,lat,lon)
                photo_conflicts=storage.find_photo_conflicts(
                    sha256_photo(photo) if photo else None,city,ward,lat,lon)
                return self.json({'matches':matches,'photo_conflicts':photo_conflicts,
                    'method':'Location-first (GPS and area); exact photo reuse is a secondary warning',
                    'disclaimer':'Review suggestions; photos never automatically merge or block reports.'})
            evidence_path = re.fullmatch(r'/api/reports/([0-9a-f-]{36})/evidence',path)
            if evidence_path:
                report_id=evidence_path.group(1)
                form,images=self.read_multipart()
                blob=images.get('photo')
                if not blob: raise ClientError('Select a photo to add as evidence')
                file_format(blob)
                note=field(form,'note')
                if len(note)>500:raise ClientError('Note must be 500 characters or fewer')
                existing=storage.get_report(report_id)
                if existing is None:raise ClientError('Report not found',404)
                if existing['is_demo']:raise ClientError('Cannot attach evidence to a demo issue',400)
                if existing['status']=='resolved':raise ClientError('Issue is resolved; report a recurrence as a new issue',409)
                filename=save_image(blob)
                try: result=storage.add_evidence(report_id,filename,note,sha256_photo(blob))
                except (ValueError,LookupError) as exc:
                    (UPLOADS/filename).unlink(missing_ok=True)
                    raise ClientError(str(exc),409)
                except Exception:
                    (UPLOADS/filename).unlink(missing_ok=True)
                    raise
                return self.json({'evidence':result,'report':storage.get_report(report_id),
                    'message':'Evidence attached to the existing issue; no new complaint created'},201)
            if path == '/api/report':
                form,images = self.read_multipart()
                photo = images.get('photo')
                if not photo: raise ClientError('A photo is required')
                file_format(photo)
                category = field(form,'category')
                if category not in (*storage.CATEGORIES,'auto'):
                    raise ClientError('Select a valid issue type')
                city = field(form,'city')
                ward = field(form,'ward')
                description = field(form,'description')
                if not city or len(city)>80 or len(ward)>80 or len(description)>1000:
                    raise ClientError('City is required; city/area max 80 characters and description max 1000')
                latitude = parse_optional_float(field(form,'latitude'),-90,90,'Latitude')
                longitude = parse_optional_float(field(form,'longitude'),-180,180,'Longitude')
                if (latitude is None)!=(longitude is None):
                    raise ClientError('Provide both latitude and longitude, or neither')
                # Ward number and locality are different fields. Server validates the
                # selected pin against the installed polygon dataset; never trust
                # a browser-submitted ward guess when a boundary match exists.
                try: pincode = validate_pin(field(form,'pincode'))
                except ValueError as exc: raise ClientError(str(exc)) from exc
                ward_number_raw = field(form,'ward_number')
                if ward_number_raw and (not ward_number_raw.isascii() or
                    not ward_number_raw.isdecimal() or not 1 <= int(ward_number_raw) <= 999):
                    raise ClientError('Ward number must be a number from 1 to 999')
                ward_result = (lookup_ward(latitude, longitude, city)
                               if latitude is not None and longitude is not None
                               else {'status':'no_coordinates'})
                if ward_result['status'] == 'matched':
                    ward_number = str(ward_result['ward_number'])
                    ward_source = 'boundary_dataset'
                else:
                    ward_number = str(int(ward_number_raw)) if ward_number_raw else None
                    ward_source = 'manual_unverified' if ward_number else None
                source,confidence='manual',None
                if category=='auto':
                    if detector.MODE=='manual': raise ClientError('AI is not enabled. Select an issue manually.')
                    ext,_=file_format(photo)
                    try: prediction=detector.detect(photo,ext)
                    except Exception as exc: raise ClientError('AI detection failed: '+str(exc),503)
                    category=prediction['top_category']
                    confidence=prediction['top_confidence']
                    if not category: raise ClientError('AI found no known issue. Choose a category manually.')
                    source=detector.MODE
                # The browser offers possible matches first. The server never silently
                # redirects new reports to another case or assumes photo equality.
                candidates=storage.find_possible_matches(category,city,ward,latitude,longitude)
                photo_conflicts=storage.find_photo_conflicts(sha256_photo(photo),city,ward,latitude,longitude)
                filename=save_image(photo)
                try:
                    result=storage.create_report({'category':category,'city':city,'ward':ward,
                           'description':description,'latitude':latitude,'longitude':longitude,
                           'ward_number':ward_number,'ward_source':ward_source,
                           'pincode':pincode,
                           'photo':filename,'detection_source':source,'confidence':confidence,
                           'photo_sha256':sha256_photo(photo)})
                except Exception:
                    (UPLOADS/filename).unlink(missing_ok=True)
                    raise
                # Optional best-effort live streaming; report storage never depends on Kafka.
                if os.getenv('KAFKA_BOOTSTRAP_SERVERS'):
                    try:
                        from analytics.kafka_events import publish
                        publish(result)
                    except Exception as exc:
                        print('Optional Kafka publisher failed:',type(exc).__name__)
                return self.json({'report':result,'possible_matches':candidates,
                    'photo_conflicts':photo_conflicts,
                    'message':'New incident submitted as a separate issue'},201)
            matched = re.fullmatch(r'/api/reports/([0-9a-f-]{36})/status',path)
            if matched:
                report_id=matched.group(1)
                if self.headers.get('Content-Type','').startswith('application/json'):
                    payload=self.read_json()
                    status=payload.get('status')
                    after_photo=None
                else:
                    payload,images=self.read_multipart()
                    status=field(payload,'status')
                    after_blob=images.get('after_photo')
                    after_photo=None
                if status not in storage.STATUSES: raise ClientError('Invalid status')
                if not storage.get_report(report_id): raise ClientError('Report not found',404)
                if not self.headers.get('Content-Type','').startswith('application/json') and after_blob:
                    after_photo=save_image(after_blob)
                record=storage.update_status(report_id,status,after_photo)
                if not record: raise ClientError('Report not found',404)
                return self.json({'report':record})
            raise ClientError('Not found',404)
        except ClientError as exc:
            self.json({'error':str(exc)},exc.status)
        except (ValueError,TypeError):
            self.json({'error':'Invalid request value'},400)
        except Exception:
            traceback.print_exc()
            self.json({'error':'Internal server error'},500)


def main():
    storage.init_db(upload_dir=UPLOADS)
    UPLOADS.mkdir(parents=True,exist_ok=True)
    host=os.getenv('HOST','127.0.0.1')
    port=int(os.getenv('PORT','8000'))
    server=ThreadingHTTPServer((host,port),Handler)
    print(f'CivicVision running at http://127.0.0.1:{port}')
    print('Demo only: no production authentication; keep on localhost unless testing on a trusted network.')
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()


if __name__=='__main__': main()

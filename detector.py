"""Genuine optional YOLO model integration. Never fabricates AI detections."""
import os
from importlib.util import find_spec
import tempfile
from pathlib import Path
from threading import Lock

ROOT = Path(__file__).resolve().parent
MODE = os.getenv('DETECTION_MODE','manual').strip().lower()
MODEL_PATH = Path(os.getenv('CIVIC_MODEL_PATH', str(ROOT / 'models' / 'civic_yolo.pt')))
_PROMPTS = [
    'pothole in road',
    'pile of garbage',
    'overflowing garbage bin',
    'open sewer drain',
    'overflowing sewage',
    'open manhole',
]
_PROMPT_CATEGORY = ('pothole','garbage','garbage','sewer','sewer','sewer')
_model = None
_lock = Lock()


def model_status():
    return {
        'mode': MODE,
        'ready': (MODE == 'world' and find_spec('ultralytics') is not None) or (MODE == 'custom' and MODEL_PATH.is_file() and find_spec('ultralytics') is not None),
        'message': (
            'Manual reporting active; no AI model loaded.' if MODE == 'manual' else
            'Ultralytics is not installed. Install requirements-ai.txt first.'
            if MODE in ('custom','world') and find_spec('ultralytics') is None else
            'Custom model file missing. Train a model or place weights at models/civic_yolo.pt.'
            if MODE == 'custom' and not MODEL_PATH.is_file() else
            'YOLO-World selected. First prediction requires Internet to download model weights.'
            if MODE == 'world' else 'Custom YOLO model selected.'
        )
    }


def _get_model():
    global _model
    if MODE == 'manual':
        raise RuntimeError('AI is disabled. Select a category manually or enable YOLO in .env.')
    with _lock:
        if _model is None:
            if MODE == 'world':
                from ultralytics import YOLOWorld
                _model = YOLOWorld('yolov8s-worldv2.pt')
                _model.set_classes(_PROMPTS)
            elif MODE == 'custom':
                if not MODEL_PATH.is_file():
                    raise FileNotFoundError('Missing custom weights: ' + str(MODEL_PATH))
                from ultralytics import YOLO
                _model = YOLO(str(MODEL_PATH))
            else:
                raise RuntimeError('DETECTION_MODE must be manual, world, or custom')
        return _model


def detect(image_bytes, suffix='.jpg'):
    model = _get_model()
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
        temp.write(image_bytes)
        image_path = temp.name
    try:
        with _lock:
            output = model.predict(image_path, conf=0.15 if MODE in ('world', 'custom') else 0.25,
                                   imgsz=896 if MODE=='world' else 640, verbose=False)
        result = output[0]
        width = int(result.orig_shape[1])
        height = int(result.orig_shape[0])
        items = []
        names = result.names
        for box in result.boxes:
            class_id = int(box.cls.item())
            name = names[class_id] if isinstance(names,dict) else names[class_id]
            if MODE == 'world':
                category = _PROMPT_CATEGORY[class_id] if 0 <= class_id < len(_PROMPT_CATEGORY) else None
            else:
                label = str(name).lower().replace('_',' ').strip()
                category = (
                    'pothole' if 'pothole' in label else
                    'garbage' if ('garbage' in label or 'trash' in label or 'waste' in label) else
                    'sewer' if any(x in label for x in ('sewer','drain','manhole','sewage')) else None
                )
            if not category:
                continue
            x1,y1,x2,y2 = [round(float(v),1) for v in box.xyxy[0].tolist()]
            items.append({'category': category,'label': str(name),
                          'confidence': round(float(box.conf.item()),4),
                          'box':[x1,y1,x2,y2]})
        items.sort(key=lambda r:r['confidence'],reverse=True)
        return {'mode':MODE,'image_size':[width,height],'detections':items,
                'top_category':items[0]['category'] if items else None,
                'top_confidence':items[0]['confidence'] if items else None,
                'warning':'AI suggestions require human review; sewer damage may be invisible in photos.'}
    finally:
        Path(image_path).unlink(missing_ok=True)

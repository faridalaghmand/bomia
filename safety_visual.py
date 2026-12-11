"""CPU-only nudity screening using the local NudeNet installation."""
from functools import lru_cache
from pathlib import Path
import sys
from threading import Lock


_inference_lock = Lock()
_EXPLICIT_REGIONS = {
    'ANUS_EXPOSED', 'BUTTOCKS_EXPOSED', 'FEMALE_BREAST_EXPOSED',
    'FEMALE_GENITALIA_EXPOSED', 'MALE_GENITALIA_EXPOSED',
}


@lru_cache(maxsize=1)
def _detector():
    local_packages = Path(__file__).resolve().parent / 'instance' / 'safety-deps'
    if local_packages.is_dir() and str(local_packages) not in sys.path:
        sys.path.append(str(local_packages))

    import cv2
    import onnxruntime
    from nudenet import nudenet

    # NudeNet 3.4.2 does not expose session options. Initialize its bundled
    # model with one inference thread so shared hosts can still spawn Codex.
    cv2.setNumThreads(1)
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1
    model = Path(nudenet.__file__).with_name('320n.onnx')
    detector = nudenet.NudeDetector.__new__(nudenet.NudeDetector)
    detector.onnx_session = onnxruntime.InferenceSession(str(model), options, providers=['CPUExecutionProvider'])
    detector.input_width = detector.input_height = 320
    detector.input_name = detector.onnx_session.get_inputs()[0].name
    return detector


def explicit_nudity_detected(cleaned_image):
    # Keep the model local and serialize access to its shared runtime.
    with _inference_lock:
        detections = _detector().detect(cleaned_image)
    return any(detection['class'] in _EXPLICIT_REGIONS for detection in detections)

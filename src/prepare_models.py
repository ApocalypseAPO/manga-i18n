"""Check the portable model folder or explicitly prepare it on a connected machine."""
import argparse

from modules.utils.download import ModelDownloader, ModelID, models_base_dir

DEFAULT_MODELS = (
    ModelID.MANGA_OCR_MOBILE_ONNX, ModelID.PORORO_ONNX,
    ModelID.RTDETR_INT8_ONNX, ModelID.COMIC_PPOCR_DET, ModelID.OSD_SCRIPT_DETECTOR_ONNX,
    ModelID.MANGA_PPOCR_REC, ModelID.PPOCR_V6_REC_SMALL, ModelID.PPOCR_V5_REC_EN_MOBILE,
    ModelID.PPOCR_V5_REC_KOREAN_MOBILE, ModelID.PPOCR_V5_REC_LATIN_MOBILE,
    ModelID.PPOCR_V5_REC_ESLAV_MOBILE, ModelID.AOT_ONNX, ModelID.LAMA_ONNX, ModelID.MIGAN_PIPELINE_ONNX,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true', help='Install missing or invalid files')
    parser.add_argument('models', nargs='*', type=ModelID, help='Optional model IDs to check')
    args = parser.parse_args()
    print(models_base_dir)
    missing = []
    for model in args.models or DEFAULT_MODELS:
        if args.download and not ModelDownloader.is_downloaded(model):
            ModelDownloader.install(model)
        ready = ModelDownloader.is_downloaded(model)
        print('OK' if ready else 'MISSING', model.value, flush=True)
        if not ready:
            missing.append(model)
    return int(bool(missing))


if __name__ == '__main__':
    raise SystemExit(main())

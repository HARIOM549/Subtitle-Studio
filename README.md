# CaptionAI - Automatic Video Subtitle Generator

## Requirements
- Python 3.10 or newer
- FFmpeg installed and available in PATH
- Internet connection on first run to download the Whisper model

## Install on Linux
```bash
sudo apt update
sudo apt install ffmpeg python3-venv
cd ai_video_subtitle_generator
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python app.py
```
Open http://127.0.0.1:5000

## Install on Windows
1. Install Python 3.10+ and FFmpeg; add FFmpeg's `bin` folder to PATH.
2. Open Command Prompt in this project folder.
3. Run:
```bat
py -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python app.py
```
4. Open http://127.0.0.1:5000

## Configuration
Defaults to the `small` Whisper model on CPU. First run downloads the model.
Environment variables:
- `WHISPER_MODEL`: `tiny`, `base`, `small`, `medium`, `large-v3`
- `WHISPER_DEVICE`: `cpu` or `cuda`
- `WHISPER_COMPUTE`: `int8` for CPU; typically `float16` for CUDA

Example (Linux):
```bash
WHISPER_MODEL=medium WHISPER_DEVICE=cpu WHISPER_COMPUTE=int8 python app.py
```

This starter creates word-based caption chunks (up to five words per caption) and burns them into the exported MP4. It also provides an SRT download. It does not yet include a manual timeline editor, translation, speaker labels, or karaoke-style per-word highlighting.

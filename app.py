"""
Subtitle Studio - Complete Word-Accurate AI Video Caption Studio
----------------------------------------------------------------
Run directly with:
    python app.py   (or python3 app.py)
"""
import os
import re
import sys
import subprocess
from pathlib import Path

BASE = Path(__file__).resolve().parent


def _bootstrap_environment():
    """Auto-switch into local venv/.venv if present, or auto-install missing packages."""
    if os.environ.get("SUBTITLE_STUDIO_BOOTSTRAPPED") == "1":
        return

    in_venv = (sys.prefix != getattr(sys, "base_prefix", sys.prefix))
    if not in_venv:
        candidates = [
            BASE / "venv" / "Scripts" / "python.exe",
            BASE / ".venv" / "Scripts" / "python.exe",
            BASE / "env" / "Scripts" / "python.exe",
            BASE / "venv" / "bin" / "python",
            BASE / ".venv" / "bin" / "python",
            BASE / "env" / "bin" / "python",
        ]
        for py_bin in candidates:
            if py_bin.is_file():
                env = os.environ.copy()
                env["SUBTITLE_STUDIO_BOOTSTRAPPED"] = "1"
                print(f"[Subtitle Studio] Auto-starting with environment: {py_bin}")
                res = subprocess.run([str(py_bin), str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
                sys.exit(res.returncode)

    missing = []
    requirements = [
        ("flask>=3.0", "flask", None),
        ("faster-whisper>=1.1.0", "faster_whisper", (1, 1, 0)),
    ]
    for pkg, import_name, min_version in requirements:
        try:
            __import__(import_name)
        except ImportError:
            missing.append(pkg)
            continue
        if min_version:
            try:
                from importlib.metadata import version
                have = tuple(int(x) for x in re.findall(r"\d+", version(pkg.split(">")[0]))[:3])
                if have < min_version:
                    missing.append(pkg)
            except Exception:
                pass

    if missing:
        print(f"[Subtitle Studio] Installing or updating: {', '.join(missing)} ...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", *missing])


_bootstrap_environment()
import re
import json
import math
import time
import uuid
import wave
import queue
import shutil
import struct
import base64
import threading
import unicodedata
import webbrowser
import urllib.request

from flask import Flask, render_template, request, send_from_directory, jsonify
from werkzeug.utils import secure_filename

OUTPUT_DIR = BASE / "outputs"
FONTS_DIR = BASE / "fonts"
OUTPUT_DIR.mkdir(exist_ok=True)
FONTS_DIR.mkdir(exist_ok=True)

ALLOWED_VIDEO = {".mp4", ".mov", ".mkv", ".avi", ".webm"}
ALLOWED_FONT = {".ttf", ".otf"}
ALLOWED_IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_AUDIO = {".mp3", ".wav", ".m4a", ".ogg", ".aac", ".webm"}
BROWSER_PLAYABLE = {".mp4", ".webm"}
DOWNLOADABLE = {"captioned_video.mp4", "captions.srt", "captions.ass"}
JOB_ID_RE = re.compile(r"^[0-9a-f]{12}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
ASSET_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]+\.(png|jpg|jpeg|webp|gif|mp3|wav|m4a|ogg|aac|webm|mp4)$")
KEEP_HOURS = 24

# --------------------------------------------------------------------------
# Speech recognition settings
# --------------------------------------------------------------------------
# "Most accurate" uses large-v3, Whisper's most accurate model, and the best one for
# Hindi and Hinglish. The first run downloads it once (about 3 GB).
MODEL_SIZE = os.environ.get("WHISPER_MODEL", "large-v3")
DEVICE = os.environ.get("WHISPER_DEVICE", "auto")
COMPUTE_TYPE = os.environ.get("WHISPER_COMPUTE", "")
CPU_THREADS = int(os.environ.get("WHISPER_THREADS", os.cpu_count() or 4))
BEAM_SIZE = int(os.environ.get("WHISPER_BEAM", "5"))
VIDEO_ENCODER = os.environ.get("VIDEO_ENCODER", "auto")
HW_ENCODERS = ("h264_nvenc", "h264_qsv", "h264_amf", "h264_videotoolbox")

SPEED_MODELS = {
    "fast": "small",          # quick drafts, more mistakes
    "balanced": "turbo",      # large-v3-turbo: close to large-v3, several times faster
    "accurate": MODEL_SIZE,   # large-v3: most accurate
}
DEFAULT_SPEED = "accurate"
VIDEO_PRESET = os.environ.get("VIDEO_PRESET", "ultrafast")

SAMPLE_RATE = 16000
AUDIO_NAME = "speech16k.wav"
# Clean, evenly loud speech is recognised better: cut rumble, then even out the volume
# so quiet words are not lost.
AUDIO_FILTER = "highpass=f=60,loudnorm=I=-16:TP=-1.5:LRA=11"
# Words Whisper is less sure about than this are marked for checking in the editor.
LOW_CONFIDENCE = float(os.environ.get("LOW_CONFIDENCE", "0.5"))
# A stretch of speech this long (seconds) with no words is transcribed again.
GAP_MIN = 0.7
# Typical lines Whisper invents on noise or music; only used to filter re-checked gaps.
HALLUCINATION_PHRASES = ("thank you", "thanks for watching", "please subscribe",
                         "subscribe to", "subtitles by", "amara org", "like and subscribe")

# (language code for Whisper, example text that shows Whisper the expected writing style).
# The example is read as "earlier speech", not as an instruction, so it is written in the
# style the captions should come out in. For Hinglish it keeps English words in English
# letters, so only the Hindi words need converting to Roman letters afterwards.
LANG_CONFIG = {
    "auto": (None, None),
    "en-in": ("en", "Hello everyone, welcome back. Today we will understand this topic step by step."),
    "hi": ("hi", "नमस्ते दोस्तों, आज हम इस वीडियो में इस टॉपिक को बहुत आसान भाषा में समझेंगे।"),
    "hi-latn": ("hi", "तो दोस्तों, आज के इस video में हम Physics का एक important chapter समझेंगे, "
                      "और exam के लिए सारे questions भी solve करेंगे।"),
    "bn": ("bn", "নমস্কার বন্ধুরা, আজ আমরা এই ভিডিওতে বাংলা ভাষায় কথা বলব।"),
    "ta": ("ta", None),
    "te": ("te", None),
    "mr": ("mr", "नमस्कार मित्रांनो, आज आपण या व्हिडिओमध्ये मराठी भाषेत बोलणार आहोत."),
    "gu": ("gu", None),
    "kn": ("kn", None),
    "ml": ("ml", None),
    "pa": ("pa", None),
    "ur": ("ur", None),
    "es": ("es", None),
    "fr": ("fr", None),
    "de": ("de", None),
    "ar": ("ar", None),
}
LANG_LABELS = {
    "en-in": "English (India)", "hi": "Hindi (Devanagari)", "hi-latn": "Hinglish (Roman)",
    "bn": "Bengali", "ta": "Tamil", "te": "Telugu", "mr": "Marathi", "gu": "Gujarati",
    "kn": "Kannada", "ml": "Malayalam", "pa": "Punjabi", "ur": "Urdu", "es": "Spanish",
    "fr": "French", "de": "German", "ar": "Arabic",
}
SYSTEM_FONTS = {
    "Noto Sans Devanagari": 1.30,
    "Nirmala UI": 1.33,
    "Mangal": 1.33,
    "Noto Sans": 1.22,
    "DejaVu Sans": 1.16,
    "Liberation Sans": 1.14,
    "Arial": 1.12,
    "Arial Black": 1.41,
    "Verdana": 1.22,
    "Tahoma": 1.21,
    "Trebuchet MS": 1.16,
    "Georgia": 1.14,
    "Times New Roman": 1.11,
    "Courier New": 1.13,
    "Impact": 1.22,
    "Comic Sans MS": 1.39,
    "Segoe UI": 1.33,
}
DEFAULT_FONT_SCALE = 1.15

ONLINE_FONTS_CATALOG = [
    {"id": "NotoSansDevanagari-Bold", "name": "Noto Sans Devanagari", "tag": "Hindi Clean", "script": "Hindi"},
    {"id": "Hind-Bold", "name": "Hind Bold", "tag": "Hindi Modern", "script": "Hindi"},
    {"id": "Teko-Bold", "name": "Teko Bold", "tag": "Hindi Tall", "script": "Hindi"},
    {"id": "RozhaOne-Regular", "name": "Rozha One", "tag": "Hindi Display", "script": "Hindi"},
    {"id": "Kalam-Bold", "name": "Kalam Handwritten", "tag": "Hindi Marker", "script": "Hindi"},
    {"id": "YatraOne-Regular", "name": "Yatra One", "tag": "Hindi Bold", "script": "Hindi"},
    {"id": "Poppins-Bold", "name": "Poppins Bold", "tag": "Modern Reels", "script": "Latin"},
    {"id": "Montserrat-Bold", "name": "Montserrat Bold", "tag": "Viral Shorts", "script": "Latin"},
    {"id": "Anton-Regular", "name": "Anton Impact", "tag": "Bold Headline", "script": "Latin"},
    {"id": "BebasNeue-Regular", "name": "Bebas Neue", "tag": "Tall Badge", "script": "Latin"},
    {"id": "Oswald-Bold", "name": "Oswald Bold", "tag": "Condensed", "script": "Latin"},
    {"id": "Bangers-Regular", "name": "Bangers Comic", "tag": "Gaming / Fun", "script": "Latin"},
]

ONLINE_FONT_URLS = {
    "Poppins-Bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/poppins/Poppins-Bold.ttf",
    "Montserrat-Bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/montserrat/Montserrat%5Bwght%5D.ttf",
    "Anton-Regular": "https://raw.githubusercontent.com/google/fonts/main/ofl/anton/Anton-Regular.ttf",
    "BebasNeue-Regular": "https://raw.githubusercontent.com/google/fonts/main/ofl/bebasneue/BebasNeue-Regular.ttf",
    "Oswald-Bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/oswald/Oswald%5Bwght%5D.ttf",
    "Bangers-Regular": "https://raw.githubusercontent.com/google/fonts/main/ofl/bangers/Bangers-Regular.ttf",
    "NotoSansDevanagari-Bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/notosansdevanagari/NotoSansDevanagari%5Bwdth%2Cwght%5D.ttf",
    "Hind-Bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/hind/Hind-Bold.ttf",
    "Teko-Bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/teko/Teko%5Bwght%5D.ttf",
    "RozhaOne-Regular": "https://raw.githubusercontent.com/google/fonts/main/ofl/rozhaone/RozhaOne-Regular.ttf",
    "Kalam-Bold": "https://raw.githubusercontent.com/google/fonts/main/ofl/kalam/Kalam-Bold.ttf",
    "YatraOne-Regular": "https://raw.githubusercontent.com/google/fonts/main/ofl/yatraone/YatraOne-Regular.ttf",
}

SUB_SIZE, SUB_GAP, SUB_GAP_BADGE = 0.72, 1.3, 1.75
LOGO_RE = re.compile(r"^logo\.(png|jpg|jpeg|webp)$")
LOGO_SPOTS = {
    "tl": "M:M", "tc": "(W-w)/2:M", "tr": "W-w-M:M",
    "bl": "M:H-h-M", "bc": "(W-w)/2:H-h-M", "br": "W-w-M:H-h-M",
}
RATIOS = {"9:16": (9, 16), "1:1": (1, 1), "4:5": (4, 5), "16:9": (16, 9)}
ANIM_MODES = ("none", "highlight", "marker", "build", "word", "bounce", "typewriter", "slide")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024 * 1024

jobs = {}
jobs_lock = threading.Lock()
active_procs = {}
active_procs_lock = threading.Lock()
job_queue = queue.Queue()
_worker_started = False
_worker_lock = threading.Lock()

_models = {}
_model_lock = threading.Lock()
_failed_plans = set()
_encoder = None


# --------------------------------------------------------------------------
# Hindi & Hinglish Normalization + Natural Code-Switched Transliteration
# --------------------------------------------------------------------------
_DEV_INDEPENDENT_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "ऑ": "o", "ऍ": "e",
}

_DEV_MATRAS = {
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ॉ": "o", "ॅ": "e",
}

_DEV_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "क्ष": "ksh", "त्र": "tr", "ज्ञ": "gy",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f",
    "ळ": "l", "ऩ": "n", "ऱ": "r", "ऴ": "l",
}

_DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

# Clean common Hindi spelling fixes when Whisper slightly mishears nasal/vowel marks
_HINDI_SPELLING_FIXES = {
    "आंखिर": "आखिर",
    "आसा": "ऐसा",
    "बेठा": "बैठा",
    "पीलेट्स": "पायलट्स",
    "पाइटर": "फाइटर",
    "सूपर": "सुपर",
    "कोम्प्यूटर": "कंप्यूटर",
    "कम्प्यूटर": "कंप्यूटर",
    "डिफेन्स": "डिफेंस",
    "सिस्टम": "सिस्टम",
}

# Natural Hinglish dictionary: preserves Hindi grammar/adverbs/markers in Roman Hindi
# while restoring standard English spelling for English nouns, adjectives & modern terms
_COMMON_HINGLISH_OVERRIDES = {
    # Pronouns & Conversational Markers
    "मैं": "main", "में": "mein", "है": "hai", "हैं": "hain", "हूँ": "hoon", "हूं": "hoon",
    "था": "tha", "थी": "thi", "थे": "the", "हो": "ho", "हों": "hon",
    "और": "aur", "या": "ya", "कि": "ki", "की": "ki", "के": "ke", "का": "ka", "को": "ko",
    "से": "se", "ने": "ne", "पर": "par", "पे": "pe", "तक": "tak", "भी": "bhi", "ही": "hi",
    "तो": "toh", "जो": "jo", "वो": "woh", "वह": "woh", "यह": "yeh", "ये": "ye",
    "इस": "is", "उस": "us", "इन": "in", "उन": "un", "हम": "hum", "तुम": "tum", "आप": "aap",
    "आखिर": "aakhir", "आंखिर": "aakhir", "ऐसा": "aisa", "आसा": "aisa", "वैसा": "waisa", "जैसा": "jaisa",
    "क्या": "kya", "क्यों": "kyun", "क्योंकि": "kyunki", "कैसे": "kaise", "कब": "kab",
    "कहाँ": "kahan", "कहां": "kahan", "कौन": "kaun", "किस": "kis", "किसके": "kiske", "इसके": "iske",
    "उसके": "uske", "उनके": "unke", "जिनके": "jinke", "कुछ": "kuch", "सब": "sab", "सभी": "sabhi",
    # Daily-use Adverbs, Adjectives & Phrases
    "बहुत": "bahut", "ज्यादा": "zyada", "ज़्यादा": "zyada", "कम": "kam", "थोड़ा": "thoda",
    "अच्छा": "achha", "अच्छे": "achhe", "अच्छी": "achhi", "खराब": "kharab", "बड़ा": "bada", "छोटा": "chhota",
    "नया": "naya", "नई": "nayi", "नये": "naye", "पुराना": "purana", "सही": "sahi", "गलत": "galat",
    "ठीक": "theek", "नहीं": "nahi", "नही": "nahi", "मत": "mat", "हाँ": "haan", "हां": "haan",
    "जी": "ji", "अब": "ab", "जब": "jab", "तब": "tab", "फिर": "phir", "अभी": "abhi",
    "आज": "aaj", "कल": "kal", "यहाँ": "yahan", "यहां": "yahan", "वहाँ": "wahan", "वहां": "wahan",
    "साथ": "saath", "बाद": "baad", "पहले": "pehle", "सामने": "saamne", "पीछे": "peeche",
    "ऊपर": "upar", "नीचे": "neeche", "अंदर": "andar", "बाहर": "bahar", "लिए": "liye", "लिये": "liye",
    "बारे": "baare", "तरह": "tarah", "वजह": "wajah", "जरूर": "zaroor", "ज़रूर": "zaroor",
    "शायद": "shayad", "बिल्कुल": "bilkul", "हमेशा": "hamesha", "कभी": "kabhi", "जल्दी": "jaldi",
    "धीरे": "dheere", "सिर्फ": "sirf", "केवल": "keval", "लेकिन": "lekin", "मगर": "magar",
    "अगर": "agar", "वरना": "warna", "इसलिए": "isliye", "ताकि": "taaki", "जबकि": "jabki",
    # Common Verbs
    "कर": "kar", "करो": "karo", "करना": "karna", "करने": "karne", "करते": "karte", "करता": "karta", "करती": "karti",
    "रहा": "raha", "रही": "rahi", "रहे": "rahe", "गया": "gaya", "गयी": "gayi", "गई": "gayi", "गए": "gaye",
    "होता": "hota", "होती": "hoti", "होते": "hote", "होगा": "hoga", "होगी": "hogi", "होंगे": "honge",
    "सकता": "sakta", "सकती": "sakti", "सकते": "sakte", "चाहिए": "chahiye",
    "देखो": "dekho", "देखिए": "dekhiye", "देखना": "dekhna", "देखते": "देखते", "देखा": "dekha",
    "सुना": "suna", "सुनो": "suno", "बोलो": "bolo", "बताओ": "batao", "समझो": "samjho",
    "जाना": "jaana", "आना": "aana", "लेना": "lena", "देना": "dena", "बैठा": "baitha", "बेठा": "baitha",
    "काम": "kaam", "नाम": "naam", "बात": "baat", "चीज": "cheez", "चीज़": "cheez", "समय": "samay", "वक्त": "waqt",
    "मेरे": "mere", "मेरा": "mera", "मेरी": "meri", "हमारे": "humare", "हमारा": "humara",
    "तुम्हारे": "tumhare", "आपके": "aapke", "आपका": "aapka", "आपकी": "aapki",
    "दोस्तों": "dosto", "दोस्त": "dost", "भाई": "bhai", "लोग": "log", "लोगों": "logon",
    # English Nouns, Adjectives & Modern Terms spoken in Hinglish
    "वीडियो": "video", "चैनल": "channel", "सब्सक्राइब": "subscribe", "लाइक": "like", "शेयर": "share",
    "डिफेंस": "defense", "डिफेन्स": "defense", "सिस्टम": "system",
    "फाइटर": "fighter", "पाइटर": "fighter", "पायलट": "pilot", "पायलट्स": "pilots", "पीलेट्स": "pilots",
    "सुपर": "super", "सूपर": "super", "कंप्यूटर": "computer", "कोम्प्यूटर": "computer", "कम्प्यूटर": "computer",
    "मिसाइल": "missile", "रडार": "radar", "टेक्नोलॉजी": "technology", "इंटरनेट": "internet",
    "मोबाइल": "mobile", "फोन": "phone", "स्मार्ट": "smart", "पावरफुल": "powerful", "डेंजरस": "dangerous",
    "स्पेशल": "special", "नॉर्मल": "normal", "रियल": "real", "फेक": "fake", "टॉप": "top", "बेस्ट": "best",
    "इंडिया": "India", "इंडियन": "Indian", "रूस": "Russia", "रशियन": "Russian", "अमेरिका": "America",
}

_NUKTA_MAP = {
    "\u0915\u093C": "क़", "\u0916\u093C": "ख़", "\u0917\u093C": "ग़",
    "\u091C\u093C": "ज़", "\u0921\u093C": "ड़", "\u0922\u093C": "ढ़", "\u092B\u093C": "फ़",
}


def _clean_hindi_word(word):
    """Fixes common Devanagari spelling errors while keeping punctuation intact."""
    m = re.match(r"^([^\w\u0900-\u097F]*)(.*?)([^\w\u0900-\u097F]*)$", word)
    lead, core, trail = m.groups() if m else ("", word, "")
    if not core:
        return word
    core_nfc = unicodedata.normalize("NFC", core)
    fixed = _HINDI_SPELLING_FIXES.get(core_nfc, core_nfc)
    return lead + fixed + trail


# More words that Hindi speakers say in English; used when Whisper writes them in Devanagari.
_COMMON_HINGLISH_OVERRIDES.update({
    "देखते": "dekhte", "समझ": "samajh", "समझे": "samjhe", "समझना": "samajhna", "समझेंगे": "samjhenge",
    "पढ़": "padh", "पढ़ो": "padho", "पढ़ना": "padhna", "पढ़ाई": "padhai", "पढ़ेंगे": "padhenge",
    "आओ": "aao", "आइए": "aaiye", "चलो": "chalo", "चलिए": "chaliye", "बच्चों": "bachchon", "बच्चे": "bachche",
    "वाला": "wala", "वाले": "wale", "वाली": "wali", "वाला।": "wala.", "यार": "yaar", "बस": "bas",
    "सारे": "saare", "सारी": "saari", "पूरा": "poora", "पूरी": "poori", "पूरे": "poore", "एक": "ek",
    "दो": "do", "तीन": "teen", "चार": "chaar", "पांच": "paanch", "पाँच": "paanch", "दस": "das",
    "क्लास": "class", "चैप्टर": "chapter", "एग्जाम": "exam", "एग्ज़ाम": "exam", "बोर्ड": "board",
    "बोर्ड्स": "boards", "टेस्ट": "test", "क्वेश्चन": "question", "क्वेश्चंस": "questions",
    "आंसर": "answer", "नोट्स": "notes", "बैच": "batch", "टीचर": "teacher", "टीचर्स": "teachers",
    "स्टूडेंट": "student", "स्टूडेंट्स": "students", "साइंस": "science", "फिजिक्स": "physics",
    "फ़िज़िक्स": "physics", "केमिस्ट्री": "chemistry", "बायोलॉजी": "biology", "मैथ्स": "maths",
    "मैथ": "math", "इंग्लिश": "English", "हिस्ट्री": "history", "जियोग्राफी": "geography",
    "लाइव": "live", "ऐप": "app", "लिंक": "link", "कमेंट": "comment", "कमेंट्स": "comments",
    "डिस्क्रिप्शन": "description", "टॉपिक": "topic", "टॉपिक्स": "topics", "सिलेबस": "syllabus",
    "प्रैक्टिस": "practice", "रिवीजन": "revision", "मार्क्स": "marks", "सेशन": "session",
    "लेक्चर": "lecture", "प्रॉब्लम": "problem", "कॉन्सेप्ट": "concept", "टीम": "team",
    "ओके": "okay", "सर": "sir", "मैम": "ma'am", "गाइज": "guys", "गाइज़": "guys", "हेलो": "hello",
    "हाय": "hi", "थैंक": "thank", "यू": "you", "सो": "so", "बट": "but", "एंड": "and",
    "राइट": "right", "ओनली": "only", "फर्स्ट": "first", "लास्ट": "last", "नेक्स्ट": "next",
    "स्टेप": "step", "फॉर्मूला": "formula", "डायग्राम": "diagram", "एग्जांपल": "example",
    "एग्ज़ाम्पल": "example", "दिवाली": "Diwali", "हैप्पी": "happy", "सरप्राइज": "surprise",
    "सरप्राइज़": "surprise", "स्पेशल": "special", "टॉपर्स": "Toppers", "टॉपर": "topper",
})

# Hinglish spellings people actually type: लड़का -> ladka, पढ़ -> padh.
_DEV_CONSONANTS[_NUKTA_MAP["\u0921\u093C"]] = "d"
_DEV_CONSONANTS[_NUKTA_MAP["\u0922\u093C"]] = "dh"
_COMMON_HINGLISH_OVERRIDES["इंपॉर्टेंट"] = "important"

_VIRAMA = "्"
_NASAL_MARKS = ("ं", "ँ")       # anusvara, chandrabindu
_LABIALS = ("p", "ph", "b", "bh", "m")


def _transliterate_devanagari_word(word):
    """Converts one Devanagari word into Roman Hinglish the way people type it.

    Uses a dictionary for common words, otherwise letter-by-letter conversion with
    Hindi schwa deletion (करना -> karna, समझना -> samajhna, बचपन -> bachpan)."""
    if not any("ऀ" <= ch <= "ॿ" for ch in word):
        return word

    m = re.match(r"^([^\wऀ-ॿ]*)(.*?)([^\wऀ-ॿ]*)$", word)
    lead, core, trail = m.groups() if m else ("", word, "")
    if not core:
        return word
    core = unicodedata.normalize("NFC", core).translate(_DEV_DIGITS)
    while core and core[-1] in "।॥":
        trail = "." + trail
        core = core[:-1]
    if not core:
        return lead + trail
    if core in _COMMON_HINGLISH_OVERRIDES:
        return lead + _COMMON_HINGLISH_OVERRIDES[core] + trail

    chars = []
    i = 0
    while i < len(core):                   # join consonant + nukta into one letter
        if i + 1 < len(core) and core[i + 1] == "़":
            chars.append(_NUKTA_MAP.get(core[i:i + 2], core[i]))
            i += 2
        else:
            chars.append(core[i])
            i += 1

    # Each unit is [consonant, vowel, ending]. vowel None = the inherent "a".
    units = []
    i = 0
    while i < len(chars):
        ch = chars[i]
        nxt = chars[i + 1] if i + 1 < len(chars) else ""
        if ch in _DEV_CONSONANTS:
            unit = [_DEV_CONSONANTS[ch], None, ""]
            if nxt == _VIRAMA:
                unit[1] = ""
                i += 2
            elif nxt in _DEV_MATRAS:
                unit[1] = _DEV_MATRAS[nxt]
                i += 2
            else:
                i += 1
            units.append(unit)
        elif ch in _DEV_INDEPENDENT_VOWELS:
            units.append(["", _DEV_INDEPENDENT_VOWELS[ch], ""])
            i += 1
        elif ch in _NASAL_MARKS:
            if units:
                units[-1][2] = "N"
            i += 1
        elif ch == "ः":
            if units:
                units[-1][2] = "h"
            i += 1
        elif ch in ("ऽ", _VIRAMA):
            i += 1
        else:
            units.append([ch, "", ""])
            i += 1
    if not units:
        return word

    def has_vowel(u):
        return u[1] is None or bool(u[1])

    n = len(units)
    # Final "a" is silent (कल -> kal) unless the word ends in a cluster (मित्र -> mitra).
    last = units[-1]
    if n > 1 and last[0] and last[1] is None and not last[2] and units[-2][1] != "":
        last[1] = ""
    # Middle "a" is silent between a vowel and a consonant+vowel (करना -> karna).
    for k in range(n - 2, 0, -1):
        u = units[k]
        if (u[0] and u[1] is None and not u[2] and has_vowel(units[k - 1])
                and units[k + 1][0] and has_vowel(units[k + 1])):
            u[1] = ""

    out = []
    for k, (cons, vowel, ending) in enumerate(units):
        vowel = "a" if vowel is None else vowel
        if cons == "v" and vowel in ("aa", "e", "ai", "o"):
            cons = "w"                                   # वाला -> wala, वो -> wo
        text = cons + vowel
        if ending == "N":
            nxt_cons = units[k + 1][0] if k + 1 < n else ""
            text += "m" if nxt_cons in _LABIALS else "n"
        elif ending == "h":
            text += "h"
        out.append(text)
    roman = "".join(out)
    roman = roman[:2] + roman[2:].replace("aay", "ay")    # bataaya -> bataya (aaya stays)
    if len(roman) > 3 and roman.endswith("aa"):
        roman = roman[:-1]                               # karnaa -> karna
    elif len(roman) > 2 and roman.endswith("ee"):
        roman = roman[:-2] + "i"                         # thee -> thi
    return lead + roman + trail


def normalize_transcript_text(text, language_key):
    """Cleans Devanagari Hindi, or converts it to Roman Hinglish (English words stay as they are)."""
    text = unicodedata.normalize("NFC", (text or "").strip())
    if not text:
        return text
    if language_key == "hi":
        return " ".join(_clean_hindi_word(w) for w in text.split())
    if language_key == "hi-latn":
        return " ".join(_transliterate_devanagari_word(w) for w in text.split())
    return text

def load_model(size, device):
    with _model_lock:
        key = (size, device)
        if key not in _models:
            from faster_whisper import WhisperModel
            compute = COMPUTE_TYPE or ("float16" if device == "cuda" else "int8")
            _models[key] = WhisperModel(size, device=device, compute_type=compute,
                                        cpu_threads=CPU_THREADS)
        return _models[key]


def model_is_loaded(size, device):
    return (size, device) in _models


def has_gpu():
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def pick_devices():
    if DEVICE == "auto":
        return ["cuda", "cpu"] if has_gpu() else ["cpu"]
    return [DEVICE]


def _clean_hotwords(raw):
    text = re.sub(r"[\r\n\t]+", " ", str(raw or "")).strip()
    return re.sub(r"\s{2,}", " ", text)[:300]


def _lang_settings(key):
    if key in LANG_CONFIG:
        return LANG_CONFIG[key]
    if re.fullmatch(r"[a-z]{2,3}", key or ""):
        return key, None
    return None, None


def _norm_text(text):
    return re.sub(r"[^\wऀ-ॿ]+", " ", (text or "").lower()).strip()


def _is_prompt_leak(text, prompt):
    """Whisper sometimes repeats the example text instead of the real speech."""
    t = _norm_text(text)
    return bool(prompt) and len(t) >= 12 and t in _norm_text(prompt)


def _is_hallucination(text):
    t = _norm_text(text)
    return len(t.split()) <= 6 and any(p in t for p in HALLUCINATION_PHRASES)


def _seg_words(seg, offset=0.0):
    """Words of one Whisper segment as dicts: start, end, word, prob."""
    out = []
    words = getattr(seg, "words", None) or []
    if words:
        for w in words:
            text = (w.word or "").strip()
            if text:
                out.append(dict(start=float(w.start) + offset, end=float(w.end) + offset,
                                word=text, prob=float(getattr(w, "probability", 0.0) or 0.0)))
        return out
    tokens = (seg.text or "").split()
    if tokens:
        start, end = float(seg.start) + offset, float(seg.end) + offset
        step = max(0.12, end - start) / len(tokens)
        for i, tok in enumerate(tokens):
            out.append(dict(start=start + i * step, end=start + (i + 1) * step, word=tok, prob=0.3))
    return out


def _looping(words):
    run, prev = 1, None
    for w in words:
        t = _norm_text(w["word"])
        if t and t == prev:
            run += 1
            if run >= 4:
                return True
        else:
            run = 1
        prev = t
    return False


def _mean_prob(words):
    return sum(w["prob"] for w in words) / len(words) if words else 0.0


def _seg_suspect(seg, words):
    """True when a segment looks wrong: repeated text, very unsure, or mostly unsure words."""
    if (getattr(seg, "compression_ratio", 0) or 0) > 2.2:
        return True
    logprob = getattr(seg, "avg_logprob", None)
    if logprob is not None and logprob < -0.9:
        return True
    if _looping(words):
        return True
    if len(words) >= 3 and sum(w["prob"] < LOW_CONFIDENCE for w in words) / len(words) > 0.5:
        return True
    return False


def _find_gaps(audio, words, VadOptions, get_speech_timestamps):
    """Stretches where the voice detector hears speech but no word was written."""
    try:
        speech = get_speech_timestamps(audio, VadOptions(
            threshold=0.3, min_silence_duration_ms=250, speech_pad_ms=100))
    except Exception as exc:
        app.logger.warning("Voice detection for the gap check failed: %s", exc)
        return []
    gaps, j, n = [], 0, len(words)
    for sp in speech:
        a, b = sp["start"] / SAMPLE_RATE, sp["end"] / SAMPLE_RATE
        if b - a < 0.4:
            continue
        while j < n and words[j]["end"] <= a:
            j += 1
        cursor, k = a, j
        while k < n and words[k]["start"] < b:
            if words[k]["start"] - cursor >= GAP_MIN:
                gaps.append((cursor, words[k]["start"]))
            cursor = max(cursor, words[k]["end"])
            k += 1
        if b - cursor >= GAP_MIN:
            gaps.append((cursor, b))
    return gaps


def _merge_ranges(items, pad, total):
    """items: (start, end, kind). Pads, merges overlaps; 'fix' wins over 'fill'."""
    ranges = sorted((max(0.0, a - pad), min(total, b + pad), kind) for a, b, kind in items)
    merged = []
    for a, b, kind in ranges:
        if merged and a <= merged[-1][1]:
            pa, pb, pk = merged[-1]
            merged[-1] = (pa, max(pb, b), "fix" if "fix" in (pk, kind) else "fill")
        else:
            merged.append((a, b, kind))
    return merged


def _redecode(model, audio, start, end, options):
    """Transcribes one stretch again with the careful settings (temperature fallback)."""
    total = len(audio) / SAMPLE_RATE
    start, end = max(0.0, start), min(total, end)
    if end - start < 1.5:                      # give Whisper a little context
        mid = (start + end) / 2
        start, end = max(0.0, mid - 0.75), min(total, mid + 0.75)
    clip = audio[int(start * SAMPLE_RATE): int(end * SAMPLE_RATE)]
    if len(clip) < SAMPLE_RATE * 0.3:
        return []
    segments, _ = model.transcribe(clip, **options)
    out = []
    for seg in segments:
        if (getattr(seg, "no_speech_prob", 0) or 0) > 0.6 and (getattr(seg, "avg_logprob", 0) or 0) < -0.7:
            continue
        if _is_prompt_leak(seg.text, options.get("initial_prompt")):
            continue
        out.append((seg, _seg_words(seg, start)))
    return out


def _overlaps(word, others):
    dur = max(0.05, word["end"] - word["start"])
    for o in others:
        shared = min(word["end"], o["end"]) - max(word["start"], o["start"])
        if shared > 0.5 * dur:
            return True
    return False


def transcribe_audio(audio_path, language_key, size, hotwords, auto_switch, report):
    """Transcribes every word. report(stage or None, fraction 0..1) updates the progress.

    1. A fast pass (batched when possible) over the speech found by the voice detector.
    2. Parts that look wrong (repeated text, very unsure) are transcribed again carefully.
    3. Stretches where speech was heard but no word came out are transcribed again, so
       quiet or fast words are not dropped.
    Time grows with the amount of speech, so short videos finish quickly."""
    from faster_whisper import BatchedInferencePipeline, decode_audio
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    audio = decode_audio(str(audio_path), sampling_rate=SAMPLE_RATE)
    total = len(audio) / SAMPLE_RATE
    if total < 0.2:
        raise JobError("This video has no usable audio.")

    error = None
    for device in pick_devices():
        for batched in (True, False):
            if (device, batched) in _failed_plans:
                continue
            try:
                if not model_is_loaded(size, device):
                    report(f"Loading the {size} speech model (the first time, it downloads once)", 0.0)
                model = load_model(size, device)
                result = _transcribe_with(model, device, audio, total, language_key, hotwords,
                                          auto_switch, batched, report, BatchedInferencePipeline,
                                          VadOptions, get_speech_timestamps)
                result["engine"] = (f"{size}, {'GPU' if device == 'cuda' else 'CPU'}"
                                    + (", batched" if batched else ""))
                return result
            except JobError:
                raise
            except Exception as exc:
                error = exc
                _failed_plans.add((device, batched))
                app.logger.warning("Transcribing on %s (batched=%s) failed, trying the next way: %s",
                                   device, batched, exc)
    raise error or JobError("Transcription failed.")


def _transcribe_with(model, device, audio, total, language_key, hotwords, auto_switch, batched,
                     report, BatchedInferencePipeline, VadOptions, get_speech_timestamps):
    key = language_key
    whisper_lang, prompt = _lang_settings(key)
    note = ""

    # ---- language ----
    detected, det_prob = None, 0.0
    if key in ("auto", "en-in"):
        report("Detecting the spoken language", 0.02)
        try:
            detected, det_prob, _ = model.detect_language(audio, vad_filter=True,
                                                          language_detection_segments=2)
        except Exception as exc:
            app.logger.warning("Language detection failed: %s", exc)
    if key == "auto":
        if detected == "ur":
            detected = "hi"   # Whisper often labels spoken Hindi as Urdu
        if detected:
            key = "en-in" if detected == "en" else detected
            whisper_lang, prompt = _lang_settings(key)
    elif key == "en-in" and auto_switch and detected in ("hi", "ur") and det_prob >= 0.6:
        # English mode on Hindi speech translates or drops words, so switch to Hinglish.
        key = "hi-latn"
        whisper_lang, prompt = _lang_settings(key)
        note = ("This video sounds like Hindi, so the captions were written in Hinglish "
                "(Roman letters). To force English, choose English (India) in Captions "
                "and press Re-transcribe.")

    # ---- pass 1: the whole video ----
    report("Writing every spoken word", 0.05)
    common = dict(language=whisper_lang, beam_size=BEAM_SIZE, word_timestamps=True,
                  condition_on_previous_text=False, initial_prompt=prompt,
                  hotwords=hotwords or None)
    vad = dict(threshold=0.3, min_silence_duration_ms=500, speech_pad_ms=400)
    if batched:
        pipe = BatchedInferencePipeline(model=model)
        seg_iter, info = pipe.transcribe(audio, vad_filter=True, vad_parameters=vad,
                                         batch_size=16 if device == "cuda" else 8, **common)
    else:
        seg_iter, info = model.transcribe(audio, vad_filter=True, vad_parameters=vad, **common)

    words, problems = [], []
    for seg in seg_iter:
        report(None, 0.05 + 0.75 * min(1.0, float(seg.end) / total))
        if _is_prompt_leak(seg.text, prompt):
            problems.append((float(seg.start), float(seg.end), "fix"))
            continue
        seg_words = _seg_words(seg)
        if _seg_suspect(seg, seg_words):
            problems.append((float(seg.start), float(seg.end), "fix"))
        words.extend(seg_words)
    words.sort(key=lambda w: w["start"])

    # ---- pass 2: re-check unsure parts and stretches with missing words ----
    report("Checking for missed or unsure words", 0.8)
    for a, b in _find_gaps(audio, words, VadOptions, get_speech_timestamps):
        problems.append((a, b, "fill"))
    ranges = _merge_ranges(problems, 0.3, total)
    ranges = ranges[: int(10 + total / 5)]            # keep the extra work proportional

    careful = dict(language=whisper_lang or info.language, beam_size=max(5, BEAM_SIZE),
                   best_of=5, temperature=[0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
                   word_timestamps=True, condition_on_previous_text=False,
                   initial_prompt=prompt, hotwords=hotwords or None, vad_filter=False)
    fixed = filled = 0
    for n, (a, b, kind) in enumerate(ranges):
        report(None, 0.8 + 0.18 * n / max(1, len(ranges)))
        try:
            results = _redecode(model, audio, a, b, careful)
        except Exception as exc:
            app.logger.warning("Re-check of %.1f-%.1f s failed: %s", a, b, exc)
            continue
        new_words = []
        for seg, seg_words in results:
            if kind == "fill" and (_is_hallucination(seg.text) or _seg_suspect(seg, seg_words)):
                continue
            new_words.extend(w for w in seg_words if a <= (w["start"] + w["end"]) / 2 <= b)
        if kind == "fill":
            added = [w for w in new_words if not _overlaps(w, words)]
            if added:
                words.extend(added)
                words.sort(key=lambda w: w["start"])
                filled += 1
        else:
            old = [w for w in words if a <= (w["start"] + w["end"]) / 2 <= b]
            better = new_words and (not old or _looping(old)
                                    or _mean_prob(new_words) >= _mean_prob(old))
            if better and not _looping(new_words):
                old_ids = {id(w) for w in old}
                words = [w for w in words if id(w) not in old_ids] + new_words
                words.sort(key=lambda w: w["start"])
                fixed += 1

    # Drop exact duplicates created where re-checked parts meet.
    clean = []
    for w in words:
        if clean and _norm_text(w["word"]) == _norm_text(clean[-1]["word"]) \
                and abs(w["start"] - clean[-1]["start"]) < 0.15:
            continue
        clean.append(w)

    report(None, 0.99)
    return dict(
        words=clean, language_key=key,
        probability=float(getattr(info, "language_probability", 0) or det_prob or 0),
        duration=total,
        speech=float(getattr(info, "duration_after_vad", 0) or total),
        note=note, fixed=fixed, filled=filled,
    )


def preload_default_model():
    """Loads the default model when the server starts, so the first video does not wait."""
    try:
        load_model(SPEED_MODELS[DEFAULT_SPEED], pick_devices()[0])
        print("[Subtitle Studio] Speech model is ready.")
    except Exception as exc:
        print(f"[Subtitle Studio] Could not preload the speech model yet: {exc}")

def pick_encoder():
    global _encoder
    if _encoder:
        return _encoder
    if VIDEO_ENCODER != "auto":
        _encoder = VIDEO_ENCODER
        return _encoder
    _encoder = "libx264"
    for name in HW_ENCODERS:
        try:
            test = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", "color=c=black:s=320x240:d=0.2", "-c:v", name, "-f", "null", "-"],
                capture_output=True, timeout=15)
            if test.returncode == 0:
                _encoder = name
                break
        except (OSError, subprocess.SubprocessError):
            break
    return _encoder


def encoder_args(name, quality="standard"):
    if name == "libx264":
        crf = "18" if quality == "high" else ("26" if quality == "draft" else "22")
        return ["-c:v", "libx264", "-preset", VIDEO_PRESET, "-crf", crf, "-threads", "0"]
    bitrate = "10M" if quality == "high" else ("4M" if quality == "draft" else "6M")
    return ["-c:v", name, "-b:v", bitrate]


def set_job(job_id, **fields):
    with jobs_lock:
        if job_id in jobs:
            jobs[job_id].update(fields)


def is_job_cancelled(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        return bool(job and job.get("cancelled"))


class JobError(Exception):
    pass


class JobCancelled(Exception):
    pass


# --------------------------------------------------------------------------
# Synthetic Audio Generator (Built-in Music & Sound Effects)
# --------------------------------------------------------------------------
def generate_builtin_audio(preset_id, dest_path):
    """Generates clean local WAV music loops or sound effects with zero external dependencies."""
    sample_rate = 44100
    presets = {
        "bgm_chill": (12.0, [261.63, 329.63, 392.00, 493.88], "pad"),
        "bgm_upbeat": (10.0, [293.66, 369.99, 440.00, 587.33], "pulse"),
        "bgm_cinema": (12.0, [196.00, 246.94, 293.66, 392.00], "pad"),
        "bgm_nunane": (10.0, [329.63, 392.00, 493.88, 659.25], "pulse"),
        "bgm_lofi": (12.0, [220.00, 261.63, 329.63, 392.00], "warm"),
        "sfx_whoosh": (0.8, [180.0, 520.0], "whoosh"),
        "sfx_ambience": (4.0, [110.0, 164.81, 220.0], "pad"),
        "sfx_water": (3.0, [392.0, 523.25], "warm"),
        "sfx_engine": (2.5, [95.0, 145.0], "pulse"),
        "sfx_pop": (0.3, [520.0, 880.0], "pop"),
    }
    dur, freqs, kind = presets.get(preset_id, presets["bgm_chill"])
    total_samples = int(sample_rate * dur)
    frames = bytearray()

    for i in range(total_samples):
        t = i / sample_rate
        env = 1.0
        if t < 0.04:
            env = t / 0.04
        elif dur - t < 0.15:
            env = max(0.0, (dur - t) / 0.15)

        val = 0.0
        if kind == "pad":
            for idx, f in enumerate(freqs):
                val += 0.16 * math.sin(2 * math.pi * f * t + idx * 0.5) * (0.8 + 0.2 * math.sin(2 * math.pi * 0.5 * t))
        elif kind == "warm":
            for idx, f in enumerate(freqs):
                val += 0.15 * (math.sin(2 * math.pi * f * t) + 0.3 * math.sin(4 * math.pi * f * t))
        elif kind == "pulse":
            beat = (t * 2.0) % 1.0
            pulse_env = math.exp(-beat * 5.0)
            note = freqs[int(t * 2.0) % len(freqs)]
            val = 0.35 * pulse_env * math.sin(2 * math.pi * note * t)
        elif kind == "whoosh":
            prog = t / dur
            f = freqs[0] + (freqs[1] - freqs[0]) * math.sin(prog * math.pi)
            val = 0.45 * math.sin(prog * math.pi) * math.sin(2 * math.pi * f * t)
        elif kind == "pop":
            prog = t / dur
            f = freqs[0] + (freqs[1] - freqs[0]) * prog
            val = 0.5 * math.exp(-prog * 10.0) * math.sin(2 * math.pi * f * t)

        sample = int(max(-32767, min(32767, val * env * 32767)))
        frames.extend(struct.pack("<h", sample))

    with wave.open(str(dest_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))


# --------------------------------------------------------------------------
# Fonts (Local + Online Google Fonts)
# --------------------------------------------------------------------------
def read_font_info(path):
    data = path.read_bytes()
    num_tables = struct.unpack(">H", data[4:6])[0]
    tables = {}
    for i in range(num_tables):
        rec = data[12 + i * 16: 28 + i * 16]
        tag = rec[:4].decode("latin-1")
        tables[tag] = struct.unpack(">II", rec[8:16])

    family = None
    off, _ = tables["name"]
    count, string_off = struct.unpack(">HH", data[off + 2: off + 6])
    best_rank = -1
    for i in range(count):
        r = off + 6 + i * 12
        platform, _enc, lang, name_id, length, str_off = struct.unpack(">6H", data[r: r + 12])
        if name_id != 1:
            continue
        raw = data[off + string_off + str_off: off + string_off + str_off + length]
        if platform == 3:
            text, rank = raw.decode("utf-16-be", "ignore"), 3 if lang == 0x409 else 2
        elif platform == 0:
            text, rank = raw.decode("utf-16-be", "ignore"), 1
        else:
            text, rank = raw.decode("mac_roman", "ignore"), 0
        if text.strip() and rank > best_rank:
            family, best_rank = text.strip(), rank

    scale = DEFAULT_FONT_SCALE
    try:
        units = struct.unpack(">H", data[tables["head"][0] + 18: tables["head"][0] + 20])[0]
        asc, desc = struct.unpack(">hh", data[tables["hhea"][0] + 4: tables["hhea"][0] + 8])
        if units and asc - desc > 0:
            scale = round((asc - desc) / units, 3)
    except (KeyError, struct.error):
        pass
    return family, scale


def list_fonts():
    fonts, seen = [], set()
    for path in sorted(FONTS_DIR.iterdir()):
        if path.suffix.lower() not in ALLOWED_FONT:
            continue
        try:
            family, scale = read_font_info(path)
        except Exception:
            continue
        if not family or family in seen:
            continue
        seen.add(family)
        fonts.append(dict(family=family, scale=scale, custom=True,
                          url=f"/fonts/file/{path.name}"))
    for family, scale in SYSTEM_FONTS.items():
        if family not in seen:
            fonts.append(dict(family=family, scale=scale, custom=False, url=None))
    return fonts


def font_scale(family):
    for f in list_fonts():
        if f["family"].lower() == family.lower():
            return f["scale"]
    return DEFAULT_FONT_SCALE


# --------------------------------------------------------------------------
# Captions & Animations (Zero Dropped Words)
# --------------------------------------------------------------------------
def build_captions(words, max_words=5, max_gap=0.85, max_duration=4.5, language_key="en-in"):
    """Groups the transcribed words into captions. Every word is kept; words Whisper was
    unsure about are listed in `low` (positions in the caption) so the editor can mark them."""
    items = []
    for w in words:
        parts = normalize_transcript_text(w["word"], language_key).split()
        if not parts:
            continue
        low = w["prob"] < LOW_CONFIDENCE
        start, end = float(w["start"]), max(float(w["end"]), float(w["start"]) + 0.05)
        step = (end - start) / len(parts)
        for i, p in enumerate(parts):
            items.append([start + i * step, start + (i + 1) * step, p, low])
    if not items:
        return []

    if language_key == "hi-latn":          # sentence case for Roman Hinglish
        new_sentence = True
        for it in items:
            if new_sentence and it[2][:1].isalpha():
                it[2] = it[2][0].upper() + it[2][1:]
            new_sentence = it[2][-1:] in ".?!"

    raw, chunk = [], []

    def flush():
        if chunk:
            raw.append((chunk[0][0], chunk[-1][1], [x[2] for x in chunk],
                        [[x[0], x[1]] for x in chunk], [i for i, x in enumerate(chunk) if x[3]]))
            chunk.clear()

    for it in items:
        if chunk:
            gap = it[0] - chunk[-1][1]
            too_long = (it[1] - chunk[0][0]) > max_duration
            if len(chunk) >= max_words or gap > max_gap or too_long:
                flush()
        chunk.append(it)
    flush()

    captions = []
    for i, (start, end, toks, times, low) in enumerate(raw):
        if i + 1 < len(raw) and end > raw[i + 1][0]:
            end = max(start + 0.08, raw[i + 1][0])
        end = max(end, start + 0.12)
        captions.append(dict(start=round(start, 2), end=round(end, 2), text=" ".join(toks),
                             words=[[round(a, 2), round(b, 2)] for a, b in times], low=low))
    return captions

def srt_time(seconds):
    ms = max(0, int(round(seconds * 1000)))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def write_srt(captions, path):
    blocks = [f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{c['text']}\n"
              for i, c in enumerate(captions, 1)]
    path.write_text("\n".join(blocks), encoding="utf-8")


def ass_time(seconds):
    cs = max(0, int(round(seconds * 100)))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02}:{s:02}.{cs:02}"


def ass_color(hex_color, opacity=1.0):
    r, g, b = hex_color[1:3], hex_color[3:5], hex_color[5:7]
    alpha = int(round((1 - max(0.0, min(1.0, opacity))) * 255))
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def esc_ass(text):
    return text.replace("\\", "/").replace("{", "(").replace("}", ")")


def word_starts(caption, count):
    start, end = caption["start"], caption["end"]
    words = caption.get("words")
    if not words or len(words) != count:
        step = (end - start) / count
        return [start + i * step for i in range(count)]
    times, prev = [], start
    for w in words:
        prev = max(prev, min(end, w[0]))
        times.append(prev)
    times[0] = start
    return times


POP = r"\fscx85\fscy85\t(0,110,\fscx100\fscy100)"
BOUNCE = r"\fscx122\fscy122\t(0,140,\fscx100\fscy100)"


def _tag(*parts):
    body = "".join(p for p in parts if p)
    return "{" + body + "}" if body else ""


def caption_events(caption, style, width, height):
    text = caption["text"].upper() if style["upper"] else caption["text"]
    start, end = caption["start"], caption["end"]
    anim = style["anim"]
    pop = POP if style["pop"] else ""
    blur = "\\blur%.1f" % (style["blur"] * height / 720) if style["blur"] > 0 else ""
    primary = ass_color(style["color"])[4:]
    highlight = "\\c&H%s&" % ass_color(style["hlColor"])[4:]

    pieces = re.split(r"(\s+)", text.strip())
    tokens = [esc_ass(t) for t in pieces[0::2] if t]
    seps = ["\\N" if "\n" in s else " " for s in pieces[1::2]]
    n = len(tokens)
    starts = word_starts(caption, n) if n else []

    def nxt(i):
        return end if i == n - 1 else starts[i + 1]

    def join(items):
        out = items[0]
        for sep, item in zip(seps, items[1:]):
            out += sep + item
        return out

    word_pos = caption.get("wordPos")
    if n and word_pos and len(word_pos) == n:
        events = []
        for i, tok in enumerate(tokens):
            at = "\\an5\\pos(%.1f,%.1f)" % (word_pos[i][0] * width, word_pos[i][1] * height)
            if anim in ("highlight", "marker", "bounce"):
                segs = [(start, starts[i], ""), (starts[i], nxt(i), highlight), (nxt(i), end, "")]
            elif anim in ("build", "typewriter"):
                segs = [(starts[i], end, "")]
            elif anim == "word":
                segs = [(starts[i], nxt(i), "")]
            else:
                segs = [(start, end, "")]
            first = True
            for s, e, colour in segs:
                if e - s < 0.01:
                    continue
                extra = BOUNCE if (anim == "bounce" and colour) else (pop if first else "")
                events.append((s, e, _tag(at, blur, colour, extra) + tok))
                first = False
        return events

    pos = caption.get("pos") or style.get("freePos")
    at = "\\an5\\pos(%.1f,%.1f)" % (pos[0] * width, pos[1] * height) if pos else ""

    if anim == "slide" and n:
        cx = (pos[0] if pos else 0.5) * width
        cy = (pos[1] if pos else (0.85 if style["position"] == "bottom" else 0.5 if style["position"] == "middle" else 0.15)) * height
        move = "\\an5\\move(%.1f,%.1f,%.1f,%.1f,0,160)" % (cx, cy + height * 0.025, cx, cy)
        return [(start, end, _tag(move, blur, pop) + join(tokens))]

    if anim == "none" or not n:
        return [(start, end, _tag(at, blur, pop) + (join(tokens) if n else ""))]

    events = []
    for i in range(n):
        s, e = starts[i], nxt(i)
        if e - s < 0.01:
            continue
        if anim == "word":
            body = _tag(at, blur, pop) + tokens[i]
        elif anim in ("highlight", "marker"):
            items = [t if j != i else "{%s}%s{\\c&H%s&}" % (highlight, t, primary)
                     for j, t in enumerate(tokens)]
            body = _tag(at, blur, pop if i == 0 else "") + join(items)
        elif anim == "bounce":
            items = [t if j != i else "{%s%s}%s{\\c&H%s&\\fscx100\\fscy100}" % (highlight, BOUNCE, t, primary)
                     for j, t in enumerate(tokens)]
            body = _tag(at, blur) + join(items)
        else:
            items = [t if j <= i else "{\\alpha&HFF&}" + t for j, t in enumerate(tokens)]
            body = _tag(at, blur, pop if i == 0 else "") + join(items)
        events.append((s, e, body))
    return events


def write_ass(captions, style, opts, width, height, path):
    font_size = style["size"] / 100 * height * font_scale(style["font"])
    margin_v = int(round(style["margin"] / 100 * height))
    margin_h = int(round(width * (1 - style["width"] / 100) / 2))
    alignment = {"bottom": 2, "middle": 5, "top": 8}[style["position"]]

    if style["box"]:
        border_style = 3
        outline = round(height * 0.010, 2)
        outline_colour = ass_color(style["boxColor"], style["boxOpacity"])
        back_colour = outline_colour
        shadow = 0
    else:
        border_style = 1
        outline = round(style["outline"] * height / 400, 2)
        outline_colour = ass_color(style["outlineColor"])
        back_colour = ass_color("#000000", 0.6)
        shadow = round(height / 250, 2) if style["shadow"] else 0

    def style_line(name, font, size, colour, bold, italic, b_style, b_outline, o_colour,
                   bk_colour, b_shadow, align, mh, mv):
        return "Style: " + ",".join(str(x) for x in [
            name, font, round(size, 2), colour, colour, o_colour, bk_colour,
            -1 if bold else 0, -1 if italic else 0, 0, 0, 100, 100, 0, 0,
            b_style, b_outline, b_shadow, align, mh, mh, mv, 1])

    t_scale = font_scale(opts["titleFont"])
    t_margin = int(round(width * 0.03))
    black, soft_black = ass_color("#000000"), ass_color("#000000", 0.6)

    def title_style(name, size_pct, colour, box_colour):
        size = size_pct / 100 * height * t_scale
        if opts["badge"]:
            box = ass_color(box_colour)
            return style_line(name, opts["titleFont"], size, ass_color(colour), True, False,
                              3, round(height * 0.006, 2), box, box, 0, 8, t_margin, 0)
        return style_line(name, opts["titleFont"], size, ass_color(colour), True, False,
                          1, round(3 * height / 400, 2), black, soft_black, 0, 8, t_margin, 0)

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        style_line("Default", style["font"], font_size, ass_color(style["color"]),
                   style["bold"], style["italic"], border_style, outline, outline_colour,
                   back_colour, shadow, alignment, margin_h, margin_v),
        title_style("Title", opts["titleSize"], opts["titleColor"], opts["titleBoxColor"]),
        title_style("Sub", opts["titleSize"] * SUB_SIZE, opts["subColor"], opts["subBoxColor"]),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    def pinned(style_name, y_pct, text):
        tag = "{\\an8\\pos(%d,%d)}" % (width // 2, int(round(y_pct / 100 * height)))
        lines.append(f"Dialogue: 1,0:00:00.00,9:59:59.00,{style_name},,0,0,0,,{tag}{esc_ass(text)}")

    if opts["title"]:
        pinned("Title", opts["titleY"], opts["title"])
    if opts["sub"]:
        gap = opts["titleSize"] * (SUB_GAP_BADGE if opts["badge"] else SUB_GAP) if opts["title"] else 0
        pinned("Sub", opts["titleY"] + gap, opts["sub"])
    for c in captions:
        for start, end, body in caption_events(c, style, width, height):
            lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,{body}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def trim_captions(captions, t0, t1):
    out = []
    for c in captions:
        if c["end"] <= t0 or c["start"] >= t1:
            continue
        words = [[w[0] - t0, w[1] - t0] for w in c["words"]] if c.get("words") else None
        out.append(dict(c, start=max(c["start"], t0) - t0, end=min(c["end"], t1) - t0,
                        words=words))
    return out


# --------------------------------------------------------------------------
# Request validation
# --------------------------------------------------------------------------
def _num(value, low, high, default):
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return default


def _color(raw, key, default):
    value = str(raw.get(key, ""))
    return value if COLOR_RE.match(value) else default


def _choice(raw, key, options, default):
    value = raw.get(key)
    return value if value in options else default


def _font(value):
    return re.sub(r"[,{}\\:'\"\r\n]", "", str(value or "")).strip()[:80] or "Noto Sans Devanagari"


def _point(value):
    try:
        x, y = float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if not (-0.5 <= x <= 1.5 and -0.5 <= y <= 1.5):
        return None
    return [x, y]


def clean_style(raw):
    raw = raw if isinstance(raw, dict) else {}
    return dict(
        font=_font(raw.get("font")),
        width=_num(raw.get("width"), 30, 100, 90),
        blur=_num(raw.get("blur"), 0, 10, 0),
        freePos=_point(raw.get("freePos")),
        size=_num(raw.get("size"), 1.5, 25, 5),
        bold=bool(raw.get("bold")),
        italic=bool(raw.get("italic")),
        upper=bool(raw.get("upper")),
        color=_color(raw, "color", "#ffffff"),
        outlineColor=_color(raw, "outlineColor", "#000000"),
        outline=_num(raw.get("outline"), 0, 10, 0),
        shadow=bool(raw.get("shadow")),
        box=bool(raw.get("box")),
        boxColor=_color(raw, "boxColor", "#000000"),
        boxOpacity=_num(raw.get("boxOpacity"), 0, 1, 0.6),
        position=_choice(raw, "position", ("bottom", "middle", "top"), "bottom"),
        margin=_num(raw.get("margin"), 0, 45, 8),
        anim=_choice(raw, "anim", ANIM_MODES, "none"),
        hlColor=_color(raw, "hlColor", "#ffd400"),
        pop=bool(raw.get("pop")),
    )


def clean_video(raw, duration):
    raw = raw if isinstance(raw, dict) else {}
    full = duration if duration > 0 else 86400.0
    trim_start = _num(raw.get("trimStart"), 0, full, 0.0)
    trim_end = _num(raw.get("trimEnd"), 0, full, full)
    if trim_end - trim_start < 0.2:
        trim_start, trim_end = 0.0, full
    title = re.sub(r"\s+", " ", str(raw.get("title", ""))).strip()[:120]

    # Clean overlay items (Elements, Images, GIFs, Talking Characters)
    overlays = []
    raw_overlays = raw.get("overlays")
    if isinstance(raw_overlays, list):
        for item in raw_overlays[:15]:
            if not isinstance(item, dict):
                continue
            file_name = secure_filename(str(item.get("file", "")))
            if not file_name or not ASSET_NAME_RE.match(file_name):
                continue
            overlays.append(dict(
                file=file_name,
                x=_num(item.get("x"), 0.0, 1.0, 0.5),
                y=_num(item.get("y"), 0.0, 1.0, 0.3),
                size=_num(item.get("size"), 4.0, 80.0, 20.0),
            ))

    bg_image = secure_filename(str(raw.get("bgImage", "")))
    if not ASSET_NAME_RE.match(bg_image):
        bg_image = ""

    audio_file = secure_filename(str(raw.get("audioFile", "")))
    if not ASSET_NAME_RE.match(audio_file):
        audio_file = ""

    return dict(
        ratio=_choice(raw, "ratio", ("original",) + tuple(RATIOS), "original"),
        fit=_choice(raw, "fit", ("crop", "blur", "color", "image"), "blur"),
        bgColor=_color(raw, "bgColor", "#000000"),
        bgImage=bg_image,
        brightness=_num(raw.get("brightness"), 0.5, 1.5, 1.0),
        contrast=_num(raw.get("contrast"), 0.5, 1.5, 1.0),
        saturation=_num(raw.get("saturation"), 0.0, 2.0, 1.0),
        volume=_num(raw.get("volume"), 0.0, 2.0, 1.0),
        audioFile=audio_file,
        audioVolume=_num(raw.get("audioVolume"), 0.0, 2.0, 0.45),
        cleanAudio=bool(raw.get("cleanAudio")),
        trimStart=trim_start,
        trimEnd=trim_end,
        res=_choice(raw, "res", ("source", "1080", "720"), "720"),
        quality=_choice(raw, "quality", ("draft", "standard", "high"), "standard"),
        burnSubtitles=bool(raw.get("burnSubtitles", True)),
        fps=int(_num(raw.get("fps"), 15, 60, 30)),
        bar=bool(raw.get("bar")),
        barColor=_color(raw, "barColor", "#ffd400"),
        title=title,
        titleColor=_color(raw, "titleColor", "#ffffff"),
        titleSize=_num(raw.get("titleSize"), 2, 20, 5),
        titleY=_num(raw.get("titleY"), 0, 90, 6),
        titleFont=_font(raw.get("titleFont")),
        badge=bool(raw.get("badge")),
        titleBoxColor=_color(raw, "titleBoxColor", "#000000"),
        sub=re.sub(r"\s+", " ", str(raw.get("sub", ""))).strip()[:120],
        subColor=_color(raw, "subColor", "#111111"),
        subBoxColor=_color(raw, "subBoxColor", "#ffd400"),
        logo=bool(raw.get("logo")),
        logoPos=_choice(raw, "logoPos", tuple(LOGO_SPOTS), "tr"),
        logoSize=_num(raw.get("logoSize"), 4, 60, 16),
        overlays=overlays,
    )


def clean_captions(raw):
    if not isinstance(raw, list) or len(raw) > 5000:
        raise JobError("Invalid captions.")
    captions = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()[:500]
        start = _num(item.get("start"), 0, 86400, None)
        end = _num(item.get("end"), 0, 86400, None)
        if not text or start is None or end is None:
            continue
        if end <= start:
            end = start + 0.5
        words = item.get("words")
        if isinstance(words, list) and len(words) == len(text.split()):
            try:
                words = [[float(w[0]), float(w[1])] for w in words]
            except (TypeError, ValueError, IndexError):
                words = None
        else:
            words = None
        count = len(text.split())
        word_pos = item.get("wordPos")
        if isinstance(word_pos, list) and len(word_pos) == count:
            word_pos = [_point(p) for p in word_pos]
            if any(p is None for p in word_pos):
                word_pos = None
        else:
            word_pos = None
        captions.append(dict(start=start, end=end, text=text, words=words,
                             pos=_point(item.get("pos")), wordPos=word_pos))
    captions.sort(key=lambda c: c["start"])
    if not captions:
        raise JobError("There are no captions to export.")
    return captions


# --------------------------------------------------------------------------
# FFmpeg helpers (with Cancellation support)
# --------------------------------------------------------------------------
def run_ffmpeg(cmd, workdir, duration=None, on_progress=None, job_id=None):
    if job_id and is_job_cancelled(job_id):
        raise JobCancelled("Export cancelled by user.")

    log_path = workdir / "ffmpeg.log"
    full = ["ffmpeg", "-hide_banner", "-nostdin", "-y",
            "-progress", "pipe:1", "-nostats"] + cmd
    proc = None
    try:
        with open(log_path, "w", encoding="utf-8", errors="replace") as log:
            proc = subprocess.Popen(full, cwd=workdir, stdout=subprocess.PIPE,
                                    stderr=log, text=True)
            if job_id:
                with active_procs_lock:
                    active_procs[job_id] = proc
            for line in proc.stdout:
                if job_id and is_job_cancelled(job_id):
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise JobCancelled("Export cancelled by user.")
                if on_progress and duration and line.startswith(("out_time_us=", "out_time_ms=")):
                    try:
                        done = int(line.split("=", 1)[1]) / 1_000_000
                        on_progress(max(0.0, min(1.0, done / duration)))
                    except ValueError:
                        pass
            proc.wait()
    except FileNotFoundError:
        raise JobError("FFmpeg was not found. Install FFmpeg and add it to your PATH.")
    finally:
        if job_id:
            with active_procs_lock:
                active_procs.pop(job_id, None)

    if job_id and is_job_cancelled(job_id):
        raise JobCancelled("Export cancelled by user.")
    if proc and proc.returncode != 0:
        detail = log_path.read_text(encoding="utf-8", errors="replace")[-800:]
        raise JobError("FFmpeg failed: " + detail.strip())


def probe_video(path):
    width, height, duration = 1280, 720, 0.0
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:stream_tags=rotate:"
                              "stream_side_data=rotation:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60).stdout
        info = json.loads(out or "{}")
        stream = (info.get("streams") or [{}])[0]
        width = int(stream.get("width") or width)
        height = int(stream.get("height") or height)
        duration = float((info.get("format") or {}).get("duration") or 0)
        rotation = (stream.get("tags") or {}).get("rotate")
        for side in stream.get("side_data_list") or []:
            rotation = side.get("rotation", rotation)
        if rotation is not None and abs(int(float(rotation))) % 180 == 90:
            width, height = height, width
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return width, height, duration


# --------------------------------------------------------------------------
# Background tasks
# --------------------------------------------------------------------------
def transcribe_job(job_id):
    with jobs_lock:
        job = dict(jobs[job_id])
    workdir = OUTPUT_DIR / job_id
    input_path = workdir / job["input_name"]
    audio_path = workdir / AUDIO_NAME
    needs_preview = input_path.suffix.lower() not in BROWSER_PLAYABLE
    started = time.time()
    preview_thread, preview_errors = None, []

    try:
        if not audio_path.is_file():
            set_job(job_id, status="running", stage="Preparing the audio", progress=1)
            try:
                run_ffmpeg(["-i", input_path.name, "-vn", "-map", "0:a:0", "-af", AUDIO_FILTER,
                            "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
                            audio_path.name], workdir)
            except JobError as exc:
                if "FFmpeg was not found" in str(exc):
                    raise
                raise JobError("Could not read audio from this video. Check that it has sound.")

        width, height, duration = probe_video(input_path)

        # Browsers cannot play MOV/MKV/AVI: make the preview copy while transcribing.
        preview_name = input_path.name
        if needs_preview:
            preview_name = "preview.mp4"
            if not (workdir / preview_name).is_file():
                def make_preview():
                    try:
                        run_ffmpeg(["-i", input_path.name, "-vf", "scale=-2:480",
                                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
                                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                                    "-movflags", "+faststart", preview_name], workdir)
                    except Exception as exc:
                        preview_errors.append(exc)
                preview_thread = threading.Thread(target=make_preview, daemon=True)
                preview_thread.start()

        def report(stage, fraction):
            fields = dict(status="running")
            if stage:
                fields["stage"] = stage
            if fraction is not None:
                fields["progress"] = round(3 + 95 * max(0.0, min(1.0, fraction)), 1)
            set_job(job_id, **fields)

        result = transcribe_audio(audio_path, job["language"], job["model"], job.get("hotwords", ""),
                                  job.get("auto_switch", True), report)
        key = result["language_key"]
        captions = build_captions(result["words"], max_words=job["max_words"], language_key=key)
        if not captions:
            raise JobError("No speech was detected in this video.")

        if preview_thread:
            set_job(job_id, stage="Finishing the preview video", progress=99)
            preview_thread.join()
            if preview_errors:
                raise JobError("Could not prepare the preview video.")

        set_job(
            job_id, status="done", stage="Ready to edit", progress=100,
            captions=captions,
            video=dict(width=width, height=height, duration=duration or result["duration"]),
            preview_url=f"/media/{job_id}/{preview_name}",
            original_filename=job.get("original_filename", input_path.name),
            language=LANG_LABELS.get(key, key), language_code=key,
            language_probability=round(result["probability"], 3),
            engine=result["engine"], transcribe_seconds=round(time.time() - started, 1),
            media_seconds=round(result["duration"], 1), speech_seconds=round(result["speech"], 1),
            word_count=sum(len(c["text"].split()) for c in captions),
            low_count=sum(len(c["low"]) for c in captions),
            fixed_parts=result["fixed"], filled_parts=result["filled"],
            lang_note=result["note"],
        )
    except JobError as exc:
        set_job(job_id, status="error", error=str(exc))
    except Exception as exc:
        app.logger.exception("Transcription %s failed", job_id)
        set_job(job_id, status="error", error=f"Processing failed: {exc}")

def _even(value):
    return max(2, int(round(value / 2)) * 2)


def canvas_size(video_w, video_h, ratio, res):
    if ratio == "original":
        w, h = video_w, video_h
        if res != "source" and min(w, h) > int(res):
            factor = int(res) / min(w, h)
            w, h = w * factor, h * factor
    else:
        a, b = RATIOS[ratio]
        base = 1080 if res == "source" else int(res)
        w, h = (base * a / b, base) if a >= b else (base, base * b / a)
    return _even(w), _even(h)


def build_filter_graph(video, opts, cw, ch, duration, fonts_rel, extra_inputs):
    parts, cur, count = [], "[0:v]", 0

    def add(filters):
        nonlocal cur, count
        count += 1
        parts.append(f"{cur}{filters}[v{count}]")
        cur = f"[v{count}]"

    look = []
    if abs(opts["brightness"] - 1) > 0.005:
        k = round(opts["brightness"], 3)
        look.append(f"colorchannelmixer=rr={k}:gg={k}:bb={k}")
    if abs(opts["contrast"] - 1) > 0.005 or abs(opts["saturation"] - 1) > 0.005:
        look.append(f"eq=contrast={opts['contrast']:.3f}:saturation={opts['saturation']:.3f}")
    if look:
        add(",".join(look))

    same_shape = abs(video["width"] / video["height"] - cw / ch) < 0.01
    if opts["ratio"] == "original" or same_shape:
        add(f"scale={cw}:{ch}")
    elif opts["fit"] == "crop":
        add(f"scale={cw}:{ch}:force_original_aspect_ratio=increase,crop={cw}:{ch}")
    elif opts["fit"] == "color":
        add(f"scale={cw}:{ch}:force_original_aspect_ratio=decrease,"
            f"pad={cw}:{ch}:(ow-iw)/2:(oh-ih)/2:color=0x{opts['bgColor'][1:]}")
    elif opts["fit"] == "image" and "bg_image" in extra_inputs:
        bg_idx = extra_inputs["bg_image"]
        parts.append(f"[{bg_idx}:v]scale={cw}:{ch}:force_original_aspect_ratio=increase,crop={cw}:{ch}[bgimg]")
        parts.append(f"{cur}scale={cw}:{ch}:force_original_aspect_ratio=decrease[fg]")
        parts.append("[bgimg][fg]overlay=(W-w)/2:(H-h)/2[vbgimg]")
        cur = "[vbgimg]"
    else:
        sw, sh = _even(cw / 8), _even(ch / 8)
        parts.append(f"{cur}split[bgsrc][fgsrc]")
        parts.append(f"[bgsrc]scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                     f"crop={sw}:{sh},gblur=sigma=4,scale={cw}:{ch},"
                     "colorchannelmixer=rr=0.7:gg=0.7:bb=0.7[bg]")
        parts.append(f"[fgsrc]scale={cw}:{ch}:force_original_aspect_ratio=decrease[fg]")
        parts.append("[bg][fg]overlay=(W-w)/2:(H-h)/2[vblur]")
        cur = "[vblur]"

    add("setsar=1")

    if "logo" in extra_inputs:
        logo_idx = extra_inputs["logo"]
        margin = int(round(cw * 0.03))
        spot = LOGO_SPOTS[opts["logoPos"]].replace("M", str(margin))
        parts.append(f"[{logo_idx}:v]scale={_even(cw * opts['logoSize'] / 100)}:-1[logo]")
        parts.append(f"{cur}[logo]overlay={spot}[vlogo]")
        cur = "[vlogo]"

    # Render Elements / Images / Talking Characters overlays
    for ov_idx, ov in extra_inputs.get("overlays", []):
        ov_w = _even(cw * ov["size"] / 100)
        cx = int(round(ov["x"] * cw))
        cy = int(round(ov["y"] * ch))
        parts.append(f"[{ov_idx}:v]scale={ov_w}:-1[ov{ov_idx}]")
        parts.append(f"{cur}[ov{ov_idx}]overlay=x={cx}-w/2:y={cy}-h/2:eof_action=repeat[vov{ov_idx}]")
        cur = f"[vov{ov_idx}]"

    if opts.get("burnSubtitles", True):
        add(f"subtitles=captions.ass:fontsdir={fonts_rel}")

    if opts["bar"] and duration > 0:
        bar_h = max(4, _even(ch * 0.008))
        parts.append(f"color=c=0x{opts['barColor'][1:]}:s={cw}x{bar_h}:r={opts['fps']}[bar]")
        parts.append(f"{cur}[bar]overlay=x='-w+w*t/{duration:.3f}':y=H-h:shortest=1[vbar]")
        cur = "[vbar]"

    parts.append(f"{cur}fps={opts['fps']},format=yuv420p[vout]")
    return ";".join(parts)


def render_job(job_id):
    with jobs_lock:
        job = dict(jobs[job_id])
    if job.get("cancelled"):
        set_job(job_id, status="cancelled", stage="Cancelled", progress=0)
        return

    workdir = OUTPUT_DIR / job_id
    style, opts, video = job["render_style"], job["render_video"], job["video"]
    started = time.time()

    try:
        set_job(job_id, status="running", stage="Rendering video", progress=1)

        full = video["duration"]
        t0 = opts["trimStart"]
        t1 = min(opts["trimEnd"], full) if full > 0 else opts["trimEnd"]
        trimmed = t0 > 0.01 or (full > 0 and t1 < full - 0.01)
        duration = (t1 - t0) if (trimmed or full > 0) else 0
        captions = trim_captions(job["render_captions"], t0, t1) if trimmed \
            else job["render_captions"]

        cw, ch = canvas_size(video["width"], video["height"], opts["ratio"], opts["res"])
        write_srt(captions, workdir / "captions.srt")
        write_ass(captions, style, opts, cw, ch, workdir / "captions.ass")

        fonts_rel = os.path.relpath(FONTS_DIR, workdir).replace("\\", "/")
        cmd = []
        if trimmed:
            cmd += ["-ss", f"{t0:.3f}", "-to", f"{t1:.3f}"]
        cmd += ["-i", job["input_name"]]

        input_idx = 1
        extra_inputs = {"overlays": []}

        logo_name = job.get("logo_name")
        if opts["logo"] and logo_name and (workdir / logo_name).is_file():
            cmd += ["-i", logo_name]
            extra_inputs["logo"] = input_idx
            input_idx += 1

        if opts["fit"] == "image" and opts["bgImage"] and (workdir / opts["bgImage"]).is_file():
            cmd += ["-i", opts["bgImage"]]
            extra_inputs["bg_image"] = input_idx
            input_idx += 1

        for ov in opts.get("overlays", []):
            if (workdir / ov["file"]).is_file():
                if ov["file"].lower().endswith(".gif"):
                    cmd += ["-ignore_loop", "0", "-i", ov["file"]]
                else:
                    cmd += ["-i", ov["file"]]
                extra_inputs["overlays"].append((input_idx, ov))
                input_idx += 1

        use_extra_audio = bool(opts["audioFile"] and (workdir / opts["audioFile"]).is_file())
        if use_extra_audio:
            cmd += ["-stream_loop", "-1", "-i", opts["audioFile"]]
            extra_inputs["audio"] = input_idx
            input_idx += 1

        fg = build_filter_graph(video, opts, cw, ch, duration, fonts_rel, extra_inputs)

        clean_filter = "highpass=f=80,lowpass=f=12000,afftdn," if opts.get("cleanAudio") else ""

        # Audio mixing (Original video audio + Extra background music/SFX)
        if use_extra_audio:
            aud_idx = extra_inputs["audio"]
            a_vol = opts["audioVolume"]
            v_vol = opts["volume"]
            if v_vol < 0.01:
                fg += f";[{aud_idx}:a]volume={a_vol:.2f},atrim=0:{max(0.1, duration):.3f},asetpts=PTS-STARTPTS[aout]"
                audio_map = ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]
            else:
                fg += (f";[0:a]{clean_filter}volume={v_vol:.2f}[a0];"
                       f"[{aud_idx}:a]volume={a_vol:.2f},atrim=0:{max(0.1, duration):.3f},asetpts=PTS-STARTPTS[a1];"
                       f"[a0][a1]amix=inputs=2:duration=first:dropout_transition=2[aout]")
                audio_map = ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]
        else:
            if opts["volume"] < 0.01:
                audio_map = ["-an"]
            else:
                audio_map = ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "160k"]
                if clean_filter or abs(opts["volume"] - 1) > 0.01:
                    audio_map += ["-af", f"{clean_filter}volume={opts['volume']:.2f}"]

        cmd += ["-filter_complex", fg, "-map", "[vout]"] + audio_map

        encoder = pick_encoder()
        tail = ["-movflags", "+faststart", "-shortest", "captioned_video.mp4"]
        progress = lambda f: set_job(job_id, progress=round(1 + 99 * f, 1))
        try:
            run_ffmpeg(cmd + encoder_args(encoder, opts["quality"]) + tail, workdir, duration=duration,
                       on_progress=progress, job_id=job_id)
        except JobCancelled:
            raise
        except JobError:
            if encoder == "libx264":
                raise
            global _encoder
            _encoder = encoder = "libx264"
            run_ffmpeg(cmd + encoder_args(encoder, opts["quality"]) + tail, workdir, duration=duration,
                       on_progress=progress, job_id=job_id)

        stamp = int(time.time())
        set_job(
            job_id, status="done", stage="Finished", progress=100,
            seconds=round(time.time() - started, 1), size=f"{cw} x {ch}", encoder=encoder,
            video_url=f"/download/{job_id}/captioned_video.mp4?v={stamp}",
            srt_url=f"/download/{job_id}/captions.srt?v={stamp}",
        )
    except JobCancelled:
        set_job(job_id, status="cancelled", stage="Export cancelled", progress=0)
    except JobError as exc:
        set_job(job_id, status="error", error=str(exc))
    except Exception as exc:
        app.logger.exception("Render %s failed", job_id)
        set_job(job_id, status="error", error=f"Rendering failed: {exc}")


def worker():
    while True:
        job_id, task = job_queue.get()
        try:
            (transcribe_job if task == "transcribe" else render_job)(job_id)
        finally:
            job_queue.task_done()


def ensure_worker():
    global _worker_started
    with _worker_lock:
        if not _worker_started:
            threading.Thread(target=worker, daemon=True).start()
            _worker_started = True


def cleanup_old_jobs():
    cutoff = time.time() - KEEP_HOURS * 3600
    with jobs_lock:
        active = {jid for jid, j in jobs.items() if j["status"] in ("queued", "running")}
    for folder in OUTPUT_DIR.iterdir():
        try:
            if folder.is_dir() and folder.name not in active and folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)
                with jobs_lock:
                    jobs.pop(folder.name, None)
        except OSError:
            pass


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
@app.get("/")
def index():
    return render_template("index.html")


def _clean_lang(raw):
    val = (raw or "auto").strip().lower()
    if val in LANG_CONFIG or re.fullmatch(r"[a-z]{2,3}", val):
        return val
    return "auto"


def _clean_speed(raw):
    return SPEED_MODELS.get(raw, SPEED_MODELS[DEFAULT_SPEED])


@app.post("/process")
def process_video():
    uploaded = request.files.get("video")
    if not uploaded or not uploaded.filename:
        return jsonify(error="Please choose a video file."), 400
    orig_name = secure_filename(uploaded.filename)
    ext = Path(orig_name).suffix.lower()
    if ext not in ALLOWED_VIDEO:
        return jsonify(error="Unsupported format. Upload MP4, MOV, MKV, AVI or WEBM."), 400

    language = _clean_lang(request.form.get("language"))
    max_words = int(_num(request.form.get("max_words"), 1, 12, 3))
    model = _clean_speed(request.form.get("speed"))
    hotwords = _clean_hotwords(request.form.get("hotwords"))

    cleanup_old_jobs()
    job_id = uuid.uuid4().hex[:12]
    workdir = OUTPUT_DIR / job_id
    workdir.mkdir(parents=True, exist_ok=True)
    input_name = f"input{ext}"
    uploaded.save(workdir / input_name)

    with jobs_lock:
        jobs[job_id] = dict(phase="transcribe", status="queued", stage="Waiting in queue",
                            progress=0, cancelled=False, input_name=input_name,
                            original_filename=orig_name, language=language,
                            max_words=max_words, model=model, hotwords=hotwords, auto_switch=True)
    ensure_worker()
    job_queue.put((job_id, "transcribe"))
    return jsonify(job_id=job_id), 202


@app.post("/replace-video/<job_id>")
def replace_video(job_id):
    """Replaces the base video inside an active editor session (Video tab Upload)."""
    with jobs_lock:
        job = jobs.get(job_id)
        if not job or not JOB_ID_RE.match(job_id):
            return jsonify(error="Session not found."), 404
        if job["status"] in ("queued", "running"):
            return jsonify(error="Session is currently busy."), 409

    uploaded = request.files.get("video")
    if not uploaded or not uploaded.filename:
        return jsonify(error="Please choose a video file."), 400
    orig_name = secure_filename(uploaded.filename)
    ext = Path(orig_name).suffix.lower()
    if ext not in ALLOWED_VIDEO:
        return jsonify(error="Unsupported video format."), 400

    workdir = OUTPUT_DIR / job_id
    input_name = f"input_{uuid.uuid4().hex[:6]}{ext}"
    uploaded.save(workdir / input_name)
    (workdir / AUDIO_NAME).unlink(missing_ok=True)
    (workdir / "preview.mp4").unlink(missing_ok=True)

    set_job(job_id, phase="transcribe", status="queued", stage="Processing new video",
            progress=0, cancelled=False, error=None, input_name=input_name,
            original_filename=orig_name, auto_switch=True)
    ensure_worker()
    job_queue.put((job_id, "transcribe"))
    return jsonify(job_id=job_id), 202


@app.post("/retranscribe/<job_id>")
def retranscribe(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job or not JOB_ID_RE.match(job_id):
            return jsonify(error="Video not found. Please upload it again."), 404
        if job["status"] in ("queued", "running"):
            return jsonify(error="This video is already being processed."), 409

    data = request.get_json(silent=True) or {}
    language = _clean_lang(data.get("language"))
    max_words = int(_num(data.get("max_words"), 1, 12, job.get("max_words", 3)))
    model = SPEED_MODELS.get(data.get("speed"), job.get("model", SPEED_MODELS[DEFAULT_SPEED]))
    hotwords = _clean_hotwords(data.get("hotwords", job.get("hotwords", "")))

    # The language chosen here is used as it is (no automatic switch).
    set_job(job_id, phase="transcribe", status="queued", stage="Re-transcribing",
            progress=0, cancelled=False, error=None, language=language, max_words=max_words,
            model=model, hotwords=hotwords, auto_switch=False)
    ensure_worker()
    job_queue.put((job_id, "transcribe"))
    return jsonify(job_id=job_id), 202

@app.post("/render/<job_id>")
def render(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job or "video" not in job:
            return jsonify(error="Video not found. Please upload it again."), 404
        if job["status"] in ("queued", "running"):
            return jsonify(error="This video is already being processed."), 409
    data = request.get_json(silent=True) or {}
    try:
        captions = clean_captions(data.get("captions"))
    except JobError as exc:
        return jsonify(error=str(exc)), 400
    style = clean_style(data.get("style"))
    opts = clean_video(data.get("video"), job["video"]["duration"])

    set_job(job_id, phase="render", status="queued", stage="Waiting in queue", progress=0,
            cancelled=False, error=None, render_captions=captions, render_style=style, render_video=opts)
    ensure_worker()
    job_queue.put((job_id, "render"))
    return jsonify(job_id=job_id), 202


@app.post("/cancel/<job_id>")
def cancel_job(job_id):
    if not JOB_ID_RE.match(job_id):
        return jsonify(error="Invalid job ID."), 400
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify(error="Job not found."), 404
        job["cancelled"] = True
        if job["status"] in ("queued", "running"):
            job["status"] = "cancelled"
            job["stage"] = "Export cancelled"

    with active_procs_lock:
        proc = active_procs.get(job_id)
    if proc:
        try:
            proc.terminate()
        except Exception:
            pass
    return jsonify(ok=True)


@app.get("/status/<job_id>")
def status(job_id):
    hidden = {"input_name", "max_words", "render_captions", "render_style", "render_video", "logo_name",
              "cancelled", "hotwords", "auto_switch", "model"}
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify(error="Job not found. The server may have restarted."), 404
        public = {k: v for k, v in job.items() if k not in hidden}
    if not (public["phase"] == "transcribe" and public["status"] == "done"):
        public.pop("captions", None)
    return jsonify(public)


@app.get("/media/<job_id>/<filename>")
def media(job_id, filename):
    safe_name = secure_filename(filename)
    ok = (
        safe_name == "preview.mp4"
        or bool(LOGO_RE.match(safe_name))
        or bool(ASSET_NAME_RE.match(safe_name))
        or (safe_name.startswith("input") and Path(safe_name).suffix in BROWSER_PLAYABLE)
    )
    folder = OUTPUT_DIR / job_id
    if not JOB_ID_RE.match(job_id) or not ok or not (folder / safe_name).is_file():
        return "File not found", 404
    return send_from_directory(folder, safe_name, conditional=True)


@app.get("/download/<job_id>/<filename>")
def download(job_id, filename):
    folder = OUTPUT_DIR / job_id
    if (not JOB_ID_RE.match(job_id) or filename not in DOWNLOADABLE
            or not (folder / filename).is_file()):
        return "File not found", 404
    inline = request.args.get("inline") == "1"
    return send_from_directory(folder, filename, as_attachment=not inline)


@app.post("/logo/<job_id>")
def upload_logo(job_id):
    with jobs_lock:
        known = job_id in jobs
    uploaded = request.files.get("logo")
    if not known or not JOB_ID_RE.match(job_id):
        return jsonify(error="Video not found. Please upload it again."), 404
    if not uploaded or not uploaded.filename:
        return jsonify(error="Please choose an image."), 400
    ext = Path(secure_filename(uploaded.filename)).suffix.lower()
    name = "logo" + ext
    if not LOGO_RE.match(name):
        return jsonify(error="Use a PNG, JPG or WEBP image."), 400
    workdir = OUTPUT_DIR / job_id
    for old in workdir.glob("logo.*"):
        old.unlink(missing_ok=True)
    uploaded.save(workdir / name)
    set_job(job_id, logo_name=name)
    return jsonify(url=f"/media/{job_id}/{name}?v={int(time.time())}")


@app.post("/asset/<job_id>")
def upload_asset(job_id):
    """Saves Elements (PNG rendered data URLs), Images, GIFs, Voiceovers, or Audio tracks."""
    with jobs_lock:
        known = job_id in jobs
    if not known or not JOB_ID_RE.match(job_id):
        return jsonify(error="Video not found. Please upload it again."), 404

    workdir = OUTPUT_DIR / job_id
    workdir.mkdir(parents=True, exist_ok=True)

    # Case 1: Multipart file upload (image, gif, audio file, or recorded voiceover)
    if "file" in request.files:
        uploaded = request.files["file"]
        if not uploaded or not uploaded.filename:
            return jsonify(error="No file selected."), 400
        ext = Path(secure_filename(uploaded.filename)).suffix.lower()
        if ext not in ALLOWED_IMAGE and ext not in ALLOWED_AUDIO:
            return jsonify(error="Unsupported asset format."), 400
        fname = f"asset_{uuid.uuid4().hex[:8]}{ext}"
        uploaded.save(workdir / fname)
        return jsonify(file=fname, url=f"/media/{job_id}/{fname}?v={int(time.time())}")

    # Case 2: JSON payload (Data URL PNG from Elements/Canvas or built-in Audio preset)
    data = request.get_json(silent=True) or {}
    if data.get("data_url"):
        raw_url = str(data["data_url"])
        if not raw_url.startswith("data:image/png;base64,"):
            return jsonify(error="Invalid image data."), 400
        b64 = raw_url.split(",", 1)[1]
        fname = f"elem_{uuid.uuid4().hex[:8]}.png"
        (workdir / fname).write_bytes(base64.b64decode(b64))
        return jsonify(file=fname, url=f"/media/{job_id}/{fname}?v={int(time.time())}")

    if data.get("audio_preset"):
        preset_id = str(data["audio_preset"])
        fname = f"audio_{uuid.uuid4().hex[:8]}.wav"
        generate_builtin_audio(preset_id, workdir / fname)
        return jsonify(file=fname, url=f"/media/{job_id}/{fname}?v={int(time.time())}")

    return jsonify(error="Invalid asset request."), 400


@app.get("/fonts")
def fonts():
    return jsonify(fonts=list_fonts(), online_catalog=ONLINE_FONTS_CATALOG)


@app.post("/fonts/online")
def install_online_font():
    data = request.get_json(silent=True) or {}
    font_id = str(data.get("id", "")).strip()
    url = ONLINE_FONT_URLS.get(font_id)
    if not url:
        return jsonify(error="Unknown online font."), 400

    dest = FONTS_DIR / f"{font_id}.ttf"
    if not dest.is_file() or dest.stat().st_size < 1024:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 SubtitleStudio/1.0"}
            )
            with urllib.request.urlopen(req, timeout=25) as resp:
                raw_bytes = resp.read()
                if len(raw_bytes) < 1024:
                    raise ValueError("Empty font response")
                dest.write_bytes(raw_bytes)
        except Exception as exc:
            dest.unlink(missing_ok=True)
            return jsonify(error=f"Could not download font (check internet connection): {exc}"), 502

    try:
        family, _ = read_font_info(dest)
    except Exception:
        family = None

    if not family:
        dest.unlink(missing_ok=True)
        return jsonify(error="Downloaded font file was invalid."), 400

    return jsonify(family=family, fonts=list_fonts())


@app.post("/fonts")
def upload_font():
    uploaded = request.files.get("font")
    if not uploaded or not uploaded.filename:
        return jsonify(error="Please choose a font file."), 400
    name = secure_filename(uploaded.filename)
    if Path(name).suffix.lower() not in ALLOWED_FONT:
        return jsonify(error="Only .ttf and .otf fonts are supported."), 400
    path = FONTS_DIR / name
    uploaded.save(path)
    try:
        family, _ = read_font_info(path)
    except Exception:
        family = None
    if not family:
        path.unlink(missing_ok=True)
        return jsonify(error="This font file could not be read."), 400
    return jsonify(family=family, fonts=list_fonts())


@app.get("/fonts/file/<filename>")
def font_file(filename):
    name = secure_filename(filename)
    if Path(name).suffix.lower() not in ALLOWED_FONT or not (FONTS_DIR / name).is_file():
        return "File not found", 404
    return send_from_directory(FONTS_DIR, name)


@app.errorhandler(413)
def too_large(_):
    return jsonify(error="File is too large. The limit is 2 GB."), 413


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    host = os.environ.get("HOST", "0.0.0.0")   # 0.0.0.0 = this computer and your network
    local_url = f"http://127.0.0.1:{port}"
    print(f"\n  Subtitle Studio is running at {local_url}")
    if host == "0.0.0.0":
        print(f"  Other computers on your network can open http://<this computer's IP>:{port}")
    print("  Press Ctrl+C to stop.\n")
    threading.Thread(target=preload_default_model, daemon=True).start()
    threading.Timer(1.0, lambda: webbrowser.open(local_url)).start()
    app.run(host=host, port=port, debug=False, threaded=True)

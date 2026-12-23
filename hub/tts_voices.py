"""Catálogo declarativo e extensível de vozes neurais (edge-tts + mapeamento kokoro-onnx)."""
from __future__ import annotations

import copy

# Estrutura declarativa por código de idioma (basta adicionar uma entrada para suportar um novo idioma).
VOICE_CATALOG: dict[str, dict] = {
    "pt-BR": {
        "label": "Português (BR)",
        "kokoro_supported": True,
        "kokoro_lang": "pt-br",
        "voices": [
            {"id": "pt-BR-FranciscaNeural", "label": "Francisca", "accent": "BR", "gender": "female",
             "style_tag": "Clara", "sample_text": "Olá! Vamos praticar pronúncia natural em português.",
             "kokoro_voice": "pf_dora"},
            {"id": "pt-BR-AntonioNeural", "label": "Antônio", "accent": "BR", "gender": "male",
             "style_tag": "Calma", "sample_text": "Olá! Este é um exemplo de voz neural para seus estudos.",
             "kokoro_voice": "pm_alex"},
            {"id": "pt-BR-ThalitaMultilingualNeural", "label": "Thalita", "accent": "BR", "gender": "female",
             "style_tag": "Versátil", "sample_text": "Ouça a entonação natural da frase antes de salvar no caderno.",
             "kokoro_voice": "pf_dora"},
            {"id": "pt-PT-RaquelNeural", "label": "Raquel", "accent": "PT", "gender": "female",
             "style_tag": "Articulada", "sample_text": "Bom dia! Podes repetir esta frase em voz alta.",
             "kokoro_voice": "pf_dora"},
            {"id": "pt-PT-DuarteNeural", "label": "Duarte", "accent": "PT", "gender": "male",
             "style_tag": "Firme", "sample_text": "Vamos treinar a escuta com um ritmo confortável.",
             "kokoro_voice": "pm_santa"},
        ],
    },
    "en": {
        "label": "English",
        "kokoro_supported": True,
        "kokoro_lang": "en-us",
        "voices": [
            {"id": "en-US-AvaNeural", "label": "Ava", "accent": "US", "gender": "female",
             "style_tag": "Expressiva", "sample_text": "Hi there! Let's practice natural English pronunciation together.",
             "kokoro_voice": "af_heart"},
            {"id": "en-US-AriaNeural", "label": "Aria", "accent": "US", "gender": "female",
             "style_tag": "Clara", "sample_text": "Repeat each line right after the subtitle appears.",
             "kokoro_voice": "af_sarah"},
            {"id": "en-US-AndrewNeural", "label": "Andrew", "accent": "US", "gender": "male",
             "style_tag": "Conversacional", "sample_text": "Hey, how have you been lately? Take your time with every word.",
             "kokoro_voice": "am_michael"},
            {"id": "en-US-BrianNeural", "label": "Brian", "accent": "US", "gender": "male",
             "style_tag": "Neutral", "sample_text": "Listening to native rhythm makes vocabulary stick faster.",
             "kokoro_voice": "am_adam"},
            {"id": "en-GB-SoniaNeural", "label": "Sonia", "accent": "UK", "gender": "female",
             "style_tag": "Britânica", "sample_text": "Good evening! Notice how the stress falls on the key words.",
             "kokoro_voice": "bf_emma"},
            {"id": "en-GB-RyanNeural", "label": "Ryan", "accent": "UK", "gender": "male",
             "style_tag": "Britânica", "sample_text": "Let's slow down slightly and focus on clear articulation.",
             "kokoro_voice": "bm_george"},
        ],
    },
    "ja": {
        "label": "日本語",
        "kokoro_supported": True,
        "kokoro_lang": "ja",
        "voices": [
            {"id": "ja-JP-NanamiNeural", "label": "Nanami", "accent": "JP", "gender": "female",
             "style_tag": "Natural", "sample_text": "こんにちは。アニメのセリフで自然な日本語を練習しましょう。",
             "kokoro_voice": "jf_alpha"},
            {"id": "ja-JP-KeitaNeural", "label": "Keita", "accent": "JP", "gender": "male",
             "style_tag": "Calma", "sample_text": "今日はいい天気ですね。ゆっくり繰り返してみましょう。",
             "kokoro_voice": "jm_kumo"},
            {"id": "en-US-AvaMultilingualNeural", "label": "Ava (Multi)", "accent": "JP/Multi", "gender": "female",
             "style_tag": "Suave", "sample_text": "この言葉の発音を聞いて、ノートに保存しましょう。",
             "kokoro_voice": "jf_gongitsune"},
            {"id": "en-US-AndrewMultilingualNeural", "label": "Andrew (Multi)", "accent": "JP/Multi", "gender": "male",
             "style_tag": "Clara", "sample_text": "次のエピソードも、集中して聞いてみましょう。",
             "kokoro_voice": "jm_kumo"},
        ],
    },
    "es": {
        "label": "Español",
        "kokoro_supported": True,
        "kokoro_lang": "es",
        "voices": [
            {"id": "es-MX-DaliaNeural", "label": "Dalia", "accent": "MX", "gender": "female",
             "style_tag": "Natural", "sample_text": "¡Hola! Practiquemos la pronunciación natural paso a paso.",
             "kokoro_voice": "ef_dora"},
            {"id": "es-MX-JorgeNeural", "label": "Jorge", "accent": "MX", "gender": "male",
             "style_tag": "Clara", "sample_text": "Escucha la frase completa y repítela en voz alta.",
             "kokoro_voice": "em_alex"},
            {"id": "es-ES-ElviraNeural", "label": "Elvira", "accent": "ES", "gender": "female",
             "style_tag": "Articulada", "sample_text": "Qué buena idea guardar esta expresión en tu cuaderno.",
             "kokoro_voice": "ef_dora"},
            {"id": "es-ES-AlvaroNeural", "label": "Álvaro", "accent": "ES", "gender": "male",
             "style_tag": "Firme", "sample_text": "Cada escena es una oportunidad para mejorar tu oído.",
             "kokoro_voice": "em_santa"},
            {"id": "es-AR-ElenaNeural", "label": "Elena", "accent": "AR", "gender": "female",
             "style_tag": "Expressiva", "sample_text": "¡Buenísimo! Sigamos con la siguiente línea del episodio.",
             "kokoro_voice": "ef_dora"},
        ],
    },
    "fr": {
        "label": "Français",
        "kokoro_supported": True,
        "kokoro_lang": "fr-fr",
        "voices": [
            {"id": "fr-FR-YvetteNeural", "label": "Yvette", "accent": "FR", "gender": "female",
             "style_tag": "Clara", "sample_text": "Bonjour ! Écoutons la prononciation naturelle de cette phrase.",
             "kokoro_voice": "ff_siwis"},
            {"id": "fr-FR-YvesNeural", "label": "Yves", "accent": "FR", "gender": "male",
             "style_tag": "Calma", "sample_text": "Répétez doucement après avoir entendu la réplique.",
             "kokoro_voice": "ff_siwis"},
            {"id": "fr-CA-SylvieNeural", "label": "Sylvie", "accent": "CA", "gender": "female",
             "style_tag": "Natural", "sample_text": "C'est une excellente façon d'enrichir votre vocabulaire.",
             "kokoro_voice": "ff_siwis"},
            {"id": "fr-CA-AntoineNeural", "label": "Antoine", "accent": "CA", "gender": "male",
             "style_tag": "Neutral", "sample_text": "Prenons un instant pour bien retenir cette expression.",
             "kokoro_voice": "ff_siwis"},
        ],
    },
    "de": {
        "label": "Deutsch",
        "kokoro_supported": False,
        "kokoro_lang": None,
        "voices": [
            {"id": "de-DE-TanjaNeural", "label": "Tanja", "accent": "DE", "gender": "female",
             "style_tag": "Clara", "sample_text": "Hallo! Lass uns die natürliche Aussprache gemeinsam üben.",
             "kokoro_voice": None},
            {"id": "de-DE-ChristophNeural", "label": "Christoph", "accent": "DE", "gender": "male",
             "style_tag": "Firme", "sample_text": "Hör genau zu und sprich den Satz laut nach.",
             "kokoro_voice": None},
            {"id": "de-AT-IngridNeural", "label": "Ingrid", "accent": "AT", "gender": "female",
             "style_tag": "Suave", "sample_text": "Jedes neue Wort wird im Kontext viel leichter verständlich.",
             "kokoro_voice": None},
            {"id": "de-CH-JanNeural", "label": "Jan", "accent": "CH", "gender": "male",
             "style_tag": "Calma", "sample_text": "Wiederhole diesen Ausdruck noch einmal in Ruhe.",
             "kokoro_voice": None},
        ],
    },
    "it": {
        "label": "Italiano",
        "kokoro_supported": True,
        "kokoro_lang": "it",
        "voices": [
            {"id": "it-IT-ElsaNeural", "label": "Elsa", "accent": "IT", "gender": "female",
             "style_tag": "Clara", "sample_text": "Ciao! Ascoltiamo insieme la pronuncia naturale di questa frase.",
             "kokoro_voice": "if_sara"},
            {"id": "it-IT-IsabellaNeural", "label": "Isabella", "accent": "IT", "gender": "female",
             "style_tag": "Expressiva", "sample_text": "Ripeti la battuta subito dopo il sottotitolo.",
             "kokoro_voice": "if_sara"},
            {"id": "it-IT-DiegoNeural", "label": "Diego", "accent": "IT", "gender": "male",
             "style_tag": "Calma", "sample_text": "Un passo alla volta, questa espressione diventerà naturale.",
             "kokoro_voice": "im_nicola"},
            {"id": "it-IT-GiuseppeMultilingualNeural", "label": "Giuseppe", "accent": "IT", "gender": "male",
             "style_tag": "Versátil", "sample_text": "Salva le parole nuove nel tuo taccuino di studio.",
             "kokoro_voice": "im_nicola"},
        ],
    },
    "ko": {
        "label": "한국어",
        "kokoro_supported": False,
        "kokoro_lang": None,
        "voices": [
            {"id": "ko-KR-SunHiNeural", "label": "SunHi", "accent": "KR", "gender": "female",
             "style_tag": "Natural", "sample_text": "안녕하세요. 자연스러운 한국어 발음을 함께 연습해 봐요.",
             "kokoro_voice": None},
            {"id": "ko-KR-InJoonNeural", "label": "InJoon", "accent": "KR", "gender": "male",
             "style_tag": "Clara", "sample_text": "자막을 듣고 큰 소리로 따라 말해 보세요.",
             "kokoro_voice": None},
            {"id": "ko-KR-HyunsuMultilingualNeural", "label": "Hyunsu", "accent": "KR", "gender": "male",
             "style_tag": "Versátil", "sample_text": "문맥 속에서 단어를 익히면 훨씬 오래 기억납니다.",
             "kokoro_voice": None},
            {"id": "en-US-AvaMultilingualNeural", "label": "Ava (Multi)", "accent": "KR/Multi", "gender": "female",
             "style_tag": "Suave", "sample_text": "오늘 배운 표현을 단어장에 저장해 두세요.",
             "kokoro_voice": None},
        ],
    },
    "zh-CN": {
        "label": "中文 (简体)",
        "kokoro_supported": True,
        "kokoro_lang": "cmn",
        "voices": [
            {"id": "zh-CN-XiaoxiaoNeural", "label": "Xiaoxiao", "accent": "CN", "gender": "female",
             "style_tag": "Natural", "sample_text": "你好！让我们一起练习自然流利的中文发音。",
             "kokoro_voice": "zf_xiaobei"},
            {"id": "zh-CN-XiaoyiNeural", "label": "Xiaoyi", "accent": "CN", "gender": "female",
             "style_tag": "Expressiva", "sample_text": "听完这句台词后，请跟着大声朗读一遍。",
             "kokoro_voice": "zf_xiaoni"},
            {"id": "zh-CN-YunxiNeural", "label": "Yunxi", "accent": "CN", "gender": "male",
             "style_tag": "Calma", "sample_text": "结合语境学习新词汇会记得更牢固。",
             "kokoro_voice": "zm_yunjian"},
            {"id": "zh-CN-YunjianNeural", "label": "Yunjian", "accent": "CN", "gender": "male",
             "style_tag": "Firme", "sample_text": "把常用的表达保存到生词本里复习吧。",
             "kokoro_voice": "zm_yunxi"},
        ],
    },
    "ru": {
        "label": "Русский",
        "kokoro_supported": False,
        "kokoro_lang": None,
        "voices": [
            {"id": "ru-RU-SvetlanaNeural", "label": "Svetlana", "accent": "RU", "gender": "female",
             "style_tag": "Clara", "sample_text": "Привет! Давайте вместе потренируем естественное произношение.",
             "kokoro_voice": None},
            {"id": "ru-RU-DmitryNeural", "label": "Dmitry", "accent": "RU", "gender": "male",
             "style_tag": "Firme", "sample_text": "Прослушайте фразу и повторите её вслух.",
             "kokoro_voice": None},
            {"id": "en-US-AvaMultilingualNeural", "label": "Ava (Multi)", "accent": "RU/Multi", "gender": "female",
             "style_tag": "Suave", "sample_text": "Сохраните новое слово в словарь для повторения.",
             "kokoro_voice": None},
            {"id": "en-US-AndrewMultilingualNeural", "label": "Andrew (Multi)", "accent": "RU/Multi", "gender": "male",
             "style_tag": "Calma", "sample_text": "Отличная работа! Переходим к следующей реплике.",
             "kokoro_voice": None},
        ],
    },
}

_ALIASES = {
    "pt": "pt-BR", "pt-br": "pt-BR", "pt_br": "pt-BR", "por": "pt-BR", "pob": "pt-BR",
    "en": "en", "en-us": "en", "en-gb": "en", "eng": "en",
    "ja": "ja", "jp": "ja", "jpn": "ja", "ja-jp": "ja",
    "es": "es", "es-es": "es", "es-mx": "es", "spa": "es",
    "fr": "fr", "fr-fr": "fr", "fre": "fr", "fra": "fr",
    "de": "de", "de-de": "de", "ger": "de", "deu": "de",
    "it": "it", "it-it": "it", "ita": "it",
    "ko": "ko", "ko-kr": "ko", "kor": "ko",
    "zh": "zh-CN", "zh-cn": "zh-CN", "zh_cn": "zh-CN", "chi": "zh-CN", "zho": "zh-CN",
    "ru": "ru", "ru-ru": "ru", "rus": "ru",
}


def normalize_lang(code: str | None, default: str = "en") -> str:
    raw = (code or "").strip().lower().replace("_", "-")
    if raw in _ALIASES:
        return _ALIASES[raw]
    base = raw.split("-")[0]
    return _ALIASES.get(base, default)


def list_catalog(lang: str | None = None) -> dict:
    """Retorna o catálogo completo ou filtrado por idioma normalizado."""
    if lang:
        norm = normalize_lang(lang)
        entry = VOICE_CATALOG.get(norm) or VOICE_CATALOG["en"]
        return {"lang": norm, **copy.deepcopy(entry)}
    return copy.deepcopy(VOICE_CATALOG)


def default_voice(lang: str | None) -> dict:
    norm = normalize_lang(lang)
    entry = VOICE_CATALOG.get(norm) or VOICE_CATALOG["en"]
    return copy.deepcopy(entry["voices"][0])


def find_voice(lang: str | None, voice_id: str | None = None) -> tuple[str, dict, dict]:
    """Retorna (lang_normalizado, entrada_idioma, entrada_voz)."""
    norm = normalize_lang(lang)
    entry = VOICE_CATALOG.get(norm) or VOICE_CATALOG["en"]
    if voice_id:
        for v in entry["voices"]:
            if v["id"] == voice_id:
                return norm, entry, v
        for code, other in VOICE_CATALOG.items():
            for v in other["voices"]:
                if v["id"] == voice_id:
                    return code, other, v
    return norm, entry, entry["voices"][0]

"""Telugu / Tamil / Kannada -> the Hindi-English (Latin) wording the intent extractor already understands.

Gnani STT in `codemix` format returns native script with number WORDS spelled out ("ఐదు వందల రూపాయలు"). This module turns such a
transcript into a Latin sentence the existing, tested extractor handles ("Ramesh ko 500 rupaye baaki likho"):
  * number words -> digits (computed here, additive/multiplicative; digits already in the text pass through),
  * known keywords (currency, credit, give/pay/write verbs, question words, yes/no) -> the extractor's own words,
  * case suffixes ("-ku", "-kku", "-ge", "-idam") are split off a name and replaced by "ko"/"ka",
  * every other word is treated as a NAME and transliterated to Latin so it can be matched against the ledger's customers.
Indic word order (name, amount, currency, credit word, verb) is already the order the extractor expects, so order is kept.
Nothing is guessed about money: a number is only emitted if every word of it was recognised.
"""
import re
from typing import Dict, List, Optional, Tuple

SUPPORTED = {"te-IN", "ta-IN", "kn-IN"}

# ----------------------------------------------------------------------------- numbers
def _w(spec: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for part in spec.split(";"):
        words, _, val = part.strip().rpartition("=")
        for word in words.split("|"):
            if word.strip():
                out[word.strip()] = int(val)
    return out

# kind: unit/tens add to the running number; "100"/"1000"/"100000" are multipliers (handled in _number_value)
_TE = _w("ఒకటి|ఒక=1;రెండు|రెండు=2;మూడు=3;నాలుగు=4;ఐదు=5;ఆరు=6;ఏడు=7;ఎనిమిది=8;తొమ్మిది=9;పది=10;పదకొండు=11;పన్నెండు=12;"
         "పదమూడు=13;పద్నాలుగు|పదునాలుగు=14;పదిహేను|పదహైదు=15;పదహారు=16;పదిహేడు|పదిహేడు=17;పద్దెనిమిది=18;పంతొమ్మిది=19;"
         "ఇరవై=20;ముప్పై=30;నలభై=40;యాభై|యాబై=50;అరవై=60;డెబ్బై=70;ఎనభై|ఎనబై=80;తొంభై=90;"
         "వంద|వందల|వందలు=100;వెయ్యి|వేల|వేలు=1000;లక్ష|లక్షలు=100000;"
         "ఇరవై ఒకటి=21")
_TA = _w("ஒன்று|ஒரு=1;இரண்டு|இரு=2;மூன்று=3;நான்கு=4;ஐந்து=5;ஆறு=6;ஏழு=7;எட்டு=8;ஒன்பது=9;பத்து=10;பதினொன்று=11;"
         "பன்னிரண்டு=12;பதிமூன்று|பதின்மூன்று=13;பதினான்கு=14;பதினைந்து=15;பதினாறு=16;பதினேழு=17;பதினெட்டு=18;பத்தொன்பது=19;"
         "இருபது=20;முப்பது=30;நாற்பது=40;ஐம்பது=50;அறுபது=60;எழுபது=70;எண்பது=80;தொண்ணூறு=90;"
         "நூறு|நூற்று=100;இருநூறு|இருநூற்று=200;முந்நூறு|முந்நூற்று=300;நானூறு|நானூற்று=400;ஐநூறு|ஐந்நூறு|ஐநூற்று=500;"
         "அறுநூறு|அறுநூற்று=600;எழுநூறு|எழுநூற்று=700;எண்ணூறு|எண்ணூற்று=800;தொள்ளாயிரம்=900;"
         "ஆயிரம்|ஆயிரத்து=1000;இலட்சம்|லட்சம்|இலட்சத்து=100000")
_KN = _w("ಒಂದು|ಒಂದ=1;ಎರಡು|ಎರಡ=2;ಮೂರು=3;ನಾಲ್ಕು=4;ಐದು=5;ಆರು=6;ಏಳು=7;ಎಂಟು=8;ಒಂಬತ್ತು=9;ಹತ್ತು=10;ಹನ್ನೊಂದು=11;ಹನ್ನೆರಡು=12;"
         "ಹದಿಮೂರು=13;ಹದಿನಾಲ್ಕು=14;ಹದಿನೈದು=15;ಹದಿನಾರು=16;ಹದಿನೇಳು=17;ಹದಿನೆಂಟು=18;ಹತ್ತೊಂಬತ್ತು=19;"
         "ಇಪ್ಪತ್ತು=20;ಮೂವತ್ತು=30;ನಲವತ್ತು=40;ಐವತ್ತು=50;ಅರವತ್ತು=60;ಎಪ್ಪತ್ತು=70;ಎಂಬತ್ತು=80;ತೊಂಬತ್ತು=90;"
         "ನೂರು|ನೂರ=100;ಇನ್ನೂರು|ಇನ್ನೂರ=200;ಮುನ್ನೂರು|ಮುನ್ನೂರ=300;ನಾನೂರು|ನಾನೂರ=400;ಐನೂರು|ಐನೂರ=500;ಆರುನೂರು=600;"
         "ಏಳುನೂರು=700;ಎಂಟುನೂರು=800;ಒಂಬೈನೂರು=900;ಸಾವಿರ|ಸಾವಿರದ=1000;ಲಕ್ಷ|ಲಕ್ಷದ=100000")
NUMBERS = {"te-IN": _TE, "ta-IN": _TA, "kn-IN": _KN}
_MULT_VALUES = {100, 1000, 100000}
_FUSED_HUNDREDS = {200, 300, 400, 500, 600, 700, 800, 900}     # Tamil / Kannada single-word hundreds: already a multiple of 100


def _number_value(values: List[int]) -> int:
    """['2','100','50'] style value list -> integer (Indian additive/multiplicative reading)."""
    total = current = 0
    for v in values:
        if v == 100:
            current = max(current, 1) * 100
        elif v in (1000, 100000):
            total += max(current, 1) * v
            current = 0
        else:
            current += v          # units, tens and fused hundreds (500) simply add
    return total + current


# ----------------------------------------------------------------------------- keywords -> extractor words
def _k(spec: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in spec.split(";"):
        words, _, target = part.strip().rpartition("=")
        for word in words.split("|"):
            if word.strip():
                out[word.strip()] = target.strip()
    return out

KEYWORDS = {
    "te-IN": _k("రూపాయలు|రూపాయల|రూపాయి|రూపాయిలు|రూ=rupaye;బాకీగా|బాకీ|బాకి=baaki;అప్పుగా|అప్పు|ఉద్దెర|ఉద్దెరగా=udhaar;"
                "రాయండి|రాయి|రాయండీ|రాసుకోండి|రాసుకో|రాయండిక=likho;"
                "ఇచ్చింది|ఇచ్చాడు|ఇచ్చారు|ఇచ్చాను|ఇచ్చేసింది|ఇచ్చేశారు|ఇచ్చేశాడు=diya;చెల్లించింది|చెల్లించాడు|చెల్లించారు=jama;"
                "ఎంత=kitna;ఉంది|ఉన్నది|ఉంటుంది|ఉన్నాయి=hai;దగ్గర=ka;"
                "అవును|ఔను|సరే|అలాగే|ఓకే|సరి=haan;వద్దు|వద్దండి|ఆపండి|ఆపు=rehne do;కాదు|లేదు=nahi;మొత్తం=total"),
    "ta-IN": _k("ரூபாய்|ரூபாயை|ரூபாய்கள்|ரூ=rupaye;கடனாக|கடனாய்|கடன்=udhaar;பாக்கி|பாக்கியை|பாக்கியாக=baaki;"
                "எழுதுங்கள்|எழுது|எழுதுங்க|எழுதிக்கொள்ளுங்கள்|எழுதிக்கோங்க|போடுங்கள்=likho;"
                "கொடுத்தார்|கொடுத்தான்|கொடுத்தாள்|கொடுத்தனர்|கொடுத்தார்கள்|கொடுத்துவிட்டார்|கொடுத்தேன்=diya;"
                "செலுத்தினார்|செலுத்தினான்|செலுத்தினாள்|செலுத்தினர்=jama;"
                "எவ்வளவு|எவ்வளோ=kitna;உள்ளது|இருக்கிறது|இருக்கு|உள்ளன=hai;"
                "ஆமாம்|ஆம்|சரி|ஓகே|சரிங்க=haan;வேண்டாம்|நிறுத்துங்கள்|நிறுத்து=rehne do;இல்லை|அல்ல=nahi;மொத்தம்=total"),
    "kn-IN": _k("ರೂಪಾಯಿ|ರೂಪಾಯಿಗಳು|ರೂಪಾಯಿಯ|ರೂ=rupaye;ಸಾಲವಾಗಿ|ಸಾಲ|ಉದ್ರಿ|ಉದ್ರಿಯಾಗಿ=udhaar;ಬಾಕಿ|ಬಾಕಿಯಾಗಿ=baaki;"
                "ಬರೆಯಿರಿ|ಬರೆ|ಬರೆದುಕೊಳ್ಳಿ|ಬರೆಯಿರಿಕ=likho;"
                "ಕೊಟ್ಟಿದ್ದಾರೆ|ಕೊಟ್ಟರು|ಕೊಟ್ಟಳು|ಕೊಟ್ಟ|ಕೊಟ್ಟಿದ್ದಾಳೆ|ಕೊಟ್ಟಿದ್ದಾನೆ|ಕೊಟ್ಟೆ=diya;ಪಾವತಿಸಿದ್ದಾರೆ|ಪಾವತಿಸಿದರು=jama;"
                "ಎಷ್ಟು=kitna;ಇದೆ|ಇವೆ=hai;ಬಳಿ|ಹತ್ತಿರ=ka;ಅವರ|ಅವರು=;"
                "ಹೌದು|ಸರಿ|ಆಯ್ತು|ಓಕೆ=haan;ಬೇಡ|ನಿಲ್ಲಿಸಿ=rehne do;ಅಲ್ಲ|ಇಲ್ಲ=nahi;ಒಟ್ಟು=total"),
}
# English words the STT writes in the speaker's script ("క్రెడిట్", "கிரெடிட்", "ಬ್ಯಾಲೆನ್ಸ್"), and the standalone case particles that
# appear when the STT splits "రమేష్ కు" in two. Mapped to the extractor's own vocabulary.
KEYWORDS["te-IN"].update(_k("కు|కి=ko;క్రెడిట్|క్రేడిట్=udhaar;పేమెంట్|పేమేంట్=payment;బ్యాలెన్స్|బాలెన్స్=balance;టోటల్=total;క్యాష్=cash;"
                            "యూపీఐ=upi;రూపీస్|రూపీ=rupaye;హిస్టరీ=history;తీసుకున్నారు|తీసుకున్నాడు|తీసుకున్నాను=liya"))
KEYWORDS["ta-IN"].update(_k("க்கு|ுக்கு=ko;இடம்|ிடம்=ka;கிரெடிட்|கிரடிட்=udhaar;பேமெண்ட்|பேமென்ட்=payment;பேலன்ஸ்|பாலன்ஸ்=balance;டோட்டல்=total;"
                            "கேஷ்|காஷ்=cash;யூபிஐ|யுபிஐ=upi;ரூபாயை|ரூபீஸ்=rupaye;ஹிஸ்டரி=history;வாங்கினார்|வாங்கினான்|வாங்கினாள்=liya"))
KEYWORDS["kn-IN"].update(_k("ಗೆ=ko;ಕ್ರೆಡಿಟ್=udhaar;ಪೇಮೆಂಟ್|ಪೇಮೆಂಟ್=payment;ಬ್ಯಾಲೆನ್ಸ್|ಬ್ಯಾಲನ್ಸ್=balance;ಟೋಟಲ್=total;ಕ್ಯಾಶ್=cash;ಯುಪಿಐ=upi;"
                            "ರೂಪೀಸ್|ರೂಪಾಯಿಗೆ=rupaye;ಹಿಸ್ಟರಿ=history;ತೆಗೆದುಕೊಂಡರು|ತಗೊಂಡರು|ತೆಗೆದುಕೊಂಡಿದ್ದಾರೆ=liya"))
# "a / one" is also the indefinite article: it only counts as a number before hundred/thousand/lakh or a currency word.
WEAK_ONE = {"te-IN": {"ఒక", "ఒకటి"}, "ta-IN": {"ஒரு", "ஒன்று"}, "kn-IN": {"ಒಂದು", "ಒಂದ"}}

KEYWORDS["te-IN"].update(_k("కస్టమర్|కస్టమర్లు|కస్టమరు=customer"))
KEYWORDS["ta-IN"].update(_k("வாடிக்கையாளர்|வாடிக்கையாளருக்கு|கஸ்டமர்=customer"))
KEYWORDS["kn-IN"].update(_k("ಗ್ರಾಹಕ|ಗ್ರಾಹಕರು|ಕಸ್ಟಮರ್=customer"))
# With an English hint the recogniser sometimes writes Telugu/Tamil/Kannada in Latin letters ("rubai koduthar"). A small romanised
# vocabulary keeps those turns working; anything not listed passes through unchanged and is treated as a name.
ROMAN = {
    "te-IN": _k("icharu|ichindi|ichadu|icchindi|icchaaru|ichcharu=diya;rupayalu|rupayulu|rupai|rupayi=rupaye;bakiga|baki|bakee|bakeega=baaki;"
                "appu|appuga|uddera=udhaar;rayandi|rayi|rayandii|rasukondi=likho;entha|ento=kitna;undi|vundi=hai;avunu|aunu|sare=haan;"
                "vaddu|vaddandi|aapandi=rehne do;ku|ki=ko;daggara|daggar=ka;kastamar=customer"),
    "ta-IN": _k("koduthar|koduthaar|koduthan|koduthal|koduttar|koduththar|koduthanga=diya;rubai|roobai|rupai|rubaai|rooba|roobaai=rupaye;"
                "kadan|kadanaga|kadanaaga=udhaar;pakki|bakki|paakki|baakki|paakkiyullathu=baaki;ezhudhungal|ezhuthungal|eludhungal|ezhudhu=likho;"
                "evvalavu|evlo|evvalo=kitna;ullathu|irukku|irukkudhu|ullatu=hai;aamam|aam|sari=haan;vendam|venaam=rehne do;"
                "ukku|kku=ko;idam|idamirundhu=ka;vaanginaar|vanginar=liya"),
    "kn-IN": _k("kottiddare|kottaru|kottidhare|kottiddaare|kottiddaru|kottidaru=diya;rupayi|rupaayi|rupayigalu|roopaayi=rupaye;"
                "saala|saalavagi|sala|saalavaagi=udhaar;baaki|baki|baakiyide=baaki;bareyiri|bareyi=likho;eshtu|yeshtu=kitna;"
                "ide|ive=hai;houdu|sari|aytu=haan;beda|nillisi=rehne do;ge|gge=ko;bali|hattira=ka;avara=;gaahaka=customer"),
}
# A word that LOOKS like a hundred/thousand/lakh form but is not in the dictionary ("மூவாயிரத்து" = three thousand, oblique form). Reading
# only the rest of such a number would silently give a SMALLER amount (3040 -> 40), so the whole amount is withheld and the dialogue
# asks "how many rupees?". Names such as Lakshmi (లక్ష్మి / ಲಕ್ಷ್ಮಿ) are excluded by the virama look-ahead.
UNPARSED_NUMBER_STEM = {
    "te-IN": re.compile(r"^(వెయ్య|వేల|వంద|లక్ష(?!్))"),
    "ta-IN": re.compile(r"ாயிர|ஆயிர|நூற்|நூறு|இலட்ச|லட்ச"),
    "kn-IN": re.compile(r"ಸಾವಿರ|ನೂರ|ಲಕ್ಷ(?!್)"),
}
# dates, spoken the usual way. Mapped to English words the date parser knows (never "kal", which is both yesterday and tomorrow).
KEYWORDS["te-IN"].update(_k("నిన్న=yesterday;ఈరోజు|ఇవాళ|ఈ రోజు=today;రేపు=tomorrow;మొన్న=day before yesterday;చెల్లింపు=payment"))
KEYWORDS["ta-IN"].update(_k("நேற்று=yesterday;இன்று=today;நாளை=tomorrow;நேற்றுமுன்தினம்|முந்தாநாள்=day before yesterday;செலுத்துதல்|செலுத்தியது=payment"))
KEYWORDS["kn-IN"].update(_k("ನಿನ್ನೆ=yesterday;ಇಂದು=today;ನಾಳೆ=tomorrow;ಮೊನ್ನೆ=day before yesterday;ಪಾವತಿ=payment"))
ROMAN["te-IN"].update(_k("ninna=yesterday;eeroju|ivala=today;repu=tomorrow;fonna=;monna=day before yesterday"))
ROMAN["ta-IN"].update(_k("netru|nettru=yesterday;indru|inru=today;naalai|nalai=tomorrow"))
ROMAN["kn-IN"].update(_k("ninne=yesterday;indu=today;naale|nale=tomorrow;monne=day before yesterday"))
# remove an entry / add a customer
KEYWORDS["te-IN"].update(_k("తొలగించండి|తొలగించు|తీసేయండి|తీసివేయండి|డిలీట్=delete;ఎంట్రీ=entry;చివరి|ఆఖరి=last;కొత్త=naya;జోడించండి|సృష్టించండి|యాడ్=banao;అనే|అనే పేరు=naam"))
KEYWORDS["ta-IN"].update(_k("நீக்குங்கள்|நீக்கு|அழிக்கவும்|டெலிட்=delete;பதிவு|என்ட்ரி=entry;கடைசி=last;புதிய=naya;உருவாக்குங்கள்|சேருங்கள்|சேர்=banao;என்ற|என்னும்|பெயருடைய=naam"))
KEYWORDS["kn-IN"].update(_k("ಅಳಿಸಿ|ತೆಗೆದುಹಾಕಿ|ತೆಗೆಯಿರಿ|ಡಿಲೀಟ್=delete;ಎಂಟ್ರಿ=entry;ಕೊನೆಯ=last;ಹೊಸ=naya;ಸೇರಿಸಿ|ರಚಿಸಿ=banao;ಎಂಬ|ಹೆಸರಿನ=naam"))
GIVE_VERB = "diya"            # "<name> ne 200 rupaye diya": the extractor needs the "ne" marker for a payment received

# case suffixes split off a name: (native suffix, extractor particle)
SUFFIXES = {
    "te-IN": [("గారికి", "ko"), ("కు", "ko"), ("కి", "ko")],
    "ta-IN": [("ுக்கு", "ko"), ("க்கு", "ko"), ("ிடம்", "ka"), ("இடம்", "ka")],
    "kn-IN": [("ಅವರಿಗೆ", "ko"), ("ಗೆ", "ko")],
}
_VIRAMA = {"ta-IN": "்", "te-IN": "్", "kn-IN": "್"}

# ----------------------------------------------------------------------------- transliteration (names)
_VOWELS = {5: "a", 6: "a", 7: "i", 8: "i", 9: "u", 10: "u", 11: "ru", 14: "e", 15: "e", 16: "ai", 18: "o", 19: "o", 20: "au"}
_SIGNS = {0x3E: "a", 0x3F: "i", 0x40: "i", 0x41: "u", 0x42: "u", 0x43: "ru", 0x46: "e", 0x47: "e", 0x48: "ai", 0x4A: "o", 0x4B: "o", 0x4C: "au"}
_CONS = {0x15: "k", 0x16: "kh", 0x17: "g", 0x18: "gh", 0x19: "ng", 0x1A: "ch", 0x1B: "chh", 0x1C: "j", 0x1D: "jh", 0x1E: "ny",
         0x1F: "t", 0x20: "th", 0x21: "d", 0x22: "dh", 0x23: "n", 0x24: "t", 0x25: "th", 0x26: "d", 0x27: "dh", 0x28: "n",
         0x2A: "p", 0x2B: "ph", 0x2C: "b", 0x2D: "bh", 0x2E: "m", 0x2F: "y", 0x30: "r", 0x31: "r", 0x32: "l", 0x33: "l",
         0x35: "v", 0x36: "sh", 0x37: "sh", 0x38: "s", 0x39: "h"}
_TA_VOW = {0x85: "a", 0x86: "a", 0x87: "i", 0x88: "i", 0x89: "u", 0x8A: "u", 0x8E: "e", 0x8F: "e", 0x90: "ai", 0x92: "o", 0x93: "o", 0x94: "au"}
_TA_SIGN = {0xBE: "a", 0xBF: "i", 0xC0: "i", 0xC1: "u", 0xC2: "u", 0xC6: "e", 0xC7: "e", 0xC8: "ai", 0xCA: "o", 0xCB: "o", 0xCC: "au"}
_TA_CONS = {0x95: "k", 0x99: "ng", 0x9A: "s", 0x9C: "j", 0x9E: "ny", 0x9F: "t", 0xA3: "n", 0xA4: "t", 0xA8: "n", 0xA9: "n",
            0xAA: "p", 0xAE: "m", 0xAF: "y", 0xB0: "r", 0xB1: "r", 0xB2: "l", 0xB3: "l", 0xB4: "zh", 0xB5: "v", 0xB6: "sh",
            0xB7: "sh", 0xB8: "s", 0xB9: "h"}


def transliterate(word: str, language: str) -> str:
    """Native-script word -> simple lowercase Latin (long vowels shortened; good enough for fuzzy customer matching)."""
    word = word.replace("‌", "").replace("‍", "")
    if language == "ta-IN":
        base, vow, sign, cons, virama, anus = 0x0B00, _TA_VOW, _TA_SIGN, _TA_CONS, 0xCD, None
    else:
        base = 0x0C00 if language == "te-IN" else 0x0C80
        vow, sign, cons, virama, anus = _VOWELS, _SIGNS, _CONS, 0x4D, (0x01, 0x02)
    out: List[str] = []
    i, n = 0, len(word)
    while i < n:
        o = ord(word[i]) - base
        if o in cons:
            nxt = ord(word[i + 1]) - base if i + 1 < n else -1
            out.append(cons[o])
            if nxt == virama:
                i += 1
            elif nxt in sign:
                out.append(sign[nxt]); i += 1
            else:
                out.append("a")
        elif o in vow:
            out.append(vow[o])
        elif anus and o in anus:
            out.append("n")
        elif o == 0x03 and language != "ta-IN":
            out.append("h")
        elif word[i].isascii() and word[i].isalnum():
            out.append(word[i].lower())
        i += 1
    return "".join(out)


_TOKEN = re.compile(r"[^\s.,!?;:।|\"'()]+")
_DIGIT_COMMAS = re.compile(r"(?<=\d),(?=\d{2,3}(?!\d))")          # 3,040 / 3,40,000 -> 3040 / 340000 (Indian or Western grouping)
_RUPEE_SIGN = re.compile(r"₹\s*([\d][\d.]*)|([\d][\d.]*)\s*₹")
_NATIVE_DIGITS = str.maketrans("౦౧౨౩౪౫౬౭౮౯೦೧೨೩೪೫೬೭೮೯௦௧௨௩௪௫௬௭௮௯०१२३४५६७८९", "0123456789" * 4)


def _split_suffix(tok: str, language: str) -> Tuple[str, Optional[str]]:
    for suf, particle in SUFFIXES[language]:
        if tok.endswith(suf) and len(tok) - len(suf) >= 2:
            stem = tok[: -len(suf)]
            if language == "ta-IN" and suf.startswith("ு") or (language == "ta-IN" and suf == "ிடம்"):
                stem += _VIRAMA["ta-IN"]                 # ரமேஷுக்கு -> ரமேஷ் + க்கு: the consonant lost its vowel sign
            return stem, particle
    return tok, None


def normalize(text: str, language: str) -> str:
    """Native-script transcript -> extractor-friendly Latin sentence. Languages other than te/ta/kn are returned unchanged."""
    if language not in SUPPORTED:
        return text
    kw, nums = KEYWORDS[language], NUMBERS[language]
    text = text.replace("‌", "").replace("‍", "").translate(_NATIVE_DIGITS)          # native digits -> ASCII
    text = _DIGIT_COMMAS.sub("", text)
    text = re.sub(r"(?<=\d)\.(?=\d)", "\u2024", text)                     # keep 340.50 as one token
    text = _RUPEE_SIGN.sub(lambda m: f" {m.group(1) or m.group(2)} rupaye ", text)
    toks = _TOKEN.findall(text)
    out: List[str] = []
    run: List[int] = []                                   # number words being collected

    def flush():
        if run:
            out.append(str(_number_value(run)))
            run.clear()

    weak = WEAK_ONE[language]
    stem = UNPARSED_NUMBER_STEM[language]
    withheld = False
    for idx, tok in enumerate(toks):
        if tok in weak and not run:
            nxt = toks[idx + 1] if idx + 1 < len(toks) else ""
            if nums.get(nxt) in _MULT_VALUES or kw.get(nxt) == "rupaye":
                run.append(nums[tok])                 # "ఒక వంద" = 100, "ஒரு ரூபாய்" = 1 rupee
            continue                                  # otherwise it is just "a/one": dropped, never an amount
        if tok in nums:
            run.append(nums[tok]); continue
        if re.fullmatch(r"\d+(\u2024\d+)?", tok):
            flush(); out.append(tok.replace("\u2024", ".")); continue
        flush()
        if tok in kw:
            if kw[tok]:
                out.append(kw[tok])
            continue
        if not tok.isascii() and tok not in kw and stem.search(tok):
            withheld = True                               # unknown form of a big number word: never read a partial amount
            continue
        stem_, particle = _split_suffix(tok, language)
        if particle and stem_ not in kw:
            out.append(transliterate(stem_, language).capitalize() or stem_)
            out.append(particle)
        elif tok.isascii():
            rom = ROMAN[language].get(tok.lower())
            if rom is None:
                out.append(tok)                           # names, UPI, cash and English words pass through unchanged
            elif rom:
                out.append(rom)                           # romanised Telugu/Tamil/Kannada word -> the extractor's vocabulary
        else:
            out.append(transliterate(tok, language).capitalize() or tok)
    flush()
    words = [w for w in out if not (withheld and re.fullmatch(r"\d+(\.\d+)?", w))]      # no digits survive a withheld amount
    if GIVE_VERB in words and "ne" not in words and "ko" not in words:
        # "<name> <amount> rupaye diya" = the customer GAVE money: the extractor marks the giver with "ne"
        for i, w in enumerate(words):
            if w[:1].isalpha() and w[:1].isupper():
                words.insert(i + 1, "ne")
                break
    return " ".join(words)

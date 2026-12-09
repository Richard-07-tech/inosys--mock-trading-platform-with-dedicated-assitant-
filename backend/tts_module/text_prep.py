"""Text normalization for clear, concise speech synthesis."""

import re
import unicodedata


_CODE_BLOCK = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
_MARKDOWN_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]+\)")
_HTML_TAG = re.compile(r"<[^>]*>")
_TRADING_PAIR = re.compile(r"\b([A-Z0-9]{2,12})/([A-Z0-9]{2,12})\b", re.IGNORECASE)
_ID_NUMBER = re.compile(
    r"\b(ticket(?:\s+(?:number|no\.?|id))?|reference(?:\s+(?:number|no\.?|id))?|"
    r"ref(?:\s*(?:number|no\.?|id))?|case(?:\s+(?:number|no\.?|id))?|"
    r"order(?:\s+(?:number|no\.?|id))?|id)(\s+is)?\s*(?:#\s*|:\s*)?(\d{2,})\b|#(\d{2,})\b",
    re.IGNORECASE,
)
_CURRENCY_AMOUNT = re.compile(r"([$€£])\s*(\d[\d,]*(?:\.\d+)?)")
_NUMBER = re.compile(r"(?<![\w])(\d[\d,]*(?:\.\d+)?)(%?)")
_MARKDOWN_PUNCTUATION = re.compile(r"(?<!\w)[#>*_~`]+|(?<=\w)[*_~`]+")
_SPACE_BEFORE_PUNCTUATION = re.compile(r"\s+([,.;!?])")
_WHITESPACE = re.compile(r"\s+")

_ONES = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)
_TENS = (
    "",
    "",
    "twenty",
    "thirty",
    "forty",
    "fifty",
    "sixty",
    "seventy",
    "eighty",
    "ninety",
)
_SCALES = ("", "thousand", "million", "billion", "trillion")
_SYMBOLS = {
    "%": " percent ",
    "&": " and ",
    "+": " plus ",
    "=": " equals ",
    "@": " at ",
    "−": " minus ",
    "×": " times ",
    "÷": " divided by ",
}
_CURRENCY_NAMES = {"$": "dollars", "€": "euros", "£": "pounds"}


def _under_thousand(value: int) -> str:
    parts: list[str] = []
    if value >= 100:
        parts.extend((_ONES[value // 100], "hundred"))
        value %= 100
    if value >= 20:
        tens = _TENS[value // 10]
        remainder = value % 10
        parts.append(f"{tens}-{_ONES[remainder]}" if remainder else tens)
    elif value:
        parts.append(_ONES[value])
    return " ".join(parts)


def _integer_to_words(value: int) -> str:
    if value == 0:
        return "zero"

    groups: list[str] = []
    scale_index = 0
    while value:
        group = value % 1000
        if group:
            words = _under_thousand(group)
            scale = _SCALES[scale_index] if scale_index < len(_SCALES) else ""
            groups.append(f"{words} {scale}".strip())
        value //= 1000
        scale_index += 1
    return " ".join(reversed(groups))


def _number_to_words(raw_number: str) -> str:
    normalized = raw_number.replace(",", "")
    whole, separator, decimal = normalized.partition(".")
    try:
        integer = int(whole)
    except ValueError:
        return raw_number
    if integer > 999_999_999_999_999:
        return " ".join(_ONES[int(digit)] for digit in whole)
    result = _integer_to_words(integer)
    if separator:
        result += " point " + " ".join(_ONES[int(digit)] for digit in decimal)
    return result


def _digits_to_words(raw_digits: str) -> str:
    return " ".join(_ONES[int(digit)] for digit in raw_digits)


def _speak_id_number(match: re.Match[str]) -> str:
    label, is_word, labelled_digits, hash_digits = match.groups()
    if labelled_digits is not None:
        return f"{label}{is_word or ''} {_digits_to_words(labelled_digits)}"
    return _digits_to_words(hash_digits)


def _speak_trading_pair(match: re.Match[str]) -> str:
    base, quote = match.groups()
    return f"{' '.join(base.upper())} to {' '.join(quote.upper())}"


def _remove_emoji(text: str) -> str:
    cleaned: list[str] = []
    for character in text:
        category = unicodedata.category(character)
        if (
            category in {"So", "Sk"}
            or character in {"\u200d", "\ufe0e", "\ufe0f"}
            or "\U0001f1e6" <= character <= "\U0001f1ff"
        ):
            continue
        cleaned.append(character)
    return "".join(cleaned)


def prepare_text(text: str) -> str:
    """Remove non-spoken markup and normalize common symbols and trading text."""
    if not isinstance(text, str):
        return ""

    prepared = _CODE_BLOCK.sub(" ", text)
    prepared = _MARKDOWN_LINK.sub(r"\1", prepared)
    prepared = _URL.sub(" ", prepared)
    prepared = _HTML_TAG.sub(" ", prepared)
    prepared = _TRADING_PAIR.sub(_speak_trading_pair, prepared)
    prepared = _ID_NUMBER.sub(_speak_id_number, prepared)
    prepared = _CURRENCY_AMOUNT.sub(
        lambda match: f"{_number_to_words(match.group(2))} {_CURRENCY_NAMES[match.group(1)]}",
        prepared,
    )
    prepared = _NUMBER.sub(
        lambda match: _number_to_words(match.group(1)) + (" percent" if match.group(2) == "%" else ""),
        prepared,
    )
    for symbol, spoken in _SYMBOLS.items():
        prepared = prepared.replace(symbol, spoken)
    prepared = _MARKDOWN_PUNCTUATION.sub(" ", prepared)
    prepared = _remove_emoji(prepared)
    prepared = _SPACE_BEFORE_PUNCTUATION.sub(r"\1", prepared)
    prepared = _WHITESPACE.sub(" ", prepared)
    return prepared.strip()


def split_into_sentences(text: str, max_chars: int = 1200) -> list[str]:
    """Split prepared text into sentence-sized chunks for progressive TTS.

    Unlike the word-level fallback in split_into_chunks, this function
    preserves full sentences wherever possible so each Deepgram call
    produces natural-sounding speech.  Very long sentences are sub-split
    at the max_chars boundary.
    """
    return split_into_chunks(text, max_chars)


def split_into_chunks(text: str, max_chars: int = 1200) -> list[str]:
    """Split prepared text near sentence boundaries without exceeding max_chars."""
    if max_chars < 1:
        raise ValueError("max_chars must be positive.")
    text = _WHITESPACE.sub(" ", text).strip()
    if not text:
        return []

    sentences = re.split(r"(?<=[.!?])\s+", text)
    chunks: list[str] = []
    current = ""

    def append_words(sentence: str) -> None:
        nonlocal current
        for word in sentence.split():
            if len(word) > max_chars:
                if current:
                    chunks.append(current)
                    current = ""
                chunks.extend(word[index : index + max_chars] for index in range(0, len(word), max_chars))
            elif not current:
                current = word
            elif len(current) + 1 + len(word) <= max_chars:
                current += f" {word}"
            else:
                chunks.append(current)
                current = word

    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        if current and len(current) + 1 + len(sentence) <= max_chars:
            current += f" {sentence}"
        elif len(sentence) <= max_chars:
            if current:
                chunks.append(current)
            current = sentence
        else:
            if current:
                chunks.append(current)
                current = ""
            append_words(sentence)

    if current:
        chunks.append(current)
    return chunks

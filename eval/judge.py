

import re
import unicodedata


def normalize(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split()).casefold()

def check_answer(answer: str, hint: str, not_found: bool = False) -> bool:
    if not_found:
        return "未找到" in answer
    target = normalize(hint)
    if not target:
        return False
    pattern = re.escape(target)
    if target[0].isdigit():
        pattern = r"(?<![\d.])" + pattern
    if target[-1].isdigit():
        pattern += r"(?![\d.])"
    return re.search(pattern, normalize(answer)) is not None

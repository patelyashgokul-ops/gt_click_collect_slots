"""Small, dependency-free helpers shared by the scheduling services."""
import re


def safe_reason(value):
    text = re.sub(r'<[^>]*>', '', str(value or ''))
    text = re.sub(r'[\x00-\x1f\x7f]', ' ', text)
    text = re.sub(
        r'(?i)\b(otp|token|password|secret|authorization|api[_ -]?key)\s*[:=]\s*\S+',
        r'\1=[redacted]', text,
    )
    return text.strip()[:500]

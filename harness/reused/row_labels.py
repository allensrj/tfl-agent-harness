"""Shared normalization of Shell, approval and display row labels."""
import re


def label_text(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return "" if value is None else str(value)


def clean_label(value) -> str:
    text = re.sub(r"(?<=\w)-\s*\n\s*(?=\w)", "-", label_text(value))
    return " ".join(text.split())


def normalize_row_label(value) -> str:
    text = clean_label(value)
    text = re.sub(r"[–—−]", "-", text)
    text = re.sub(r"[‘’]", "'", text)
    text = re.sub(r"[“”]", '"', text)
    return text.casefold()

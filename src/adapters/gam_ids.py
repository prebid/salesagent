def validate_numeric_id(id_str: str) -> bool:
    return id_str.isascii() and id_str.isdecimal() and len(id_str) <= 20

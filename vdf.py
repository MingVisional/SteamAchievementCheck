def _tokenize(text):
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if ch in " \t\r\n\ufeff":
            i += 1
            continue
        if ch == "/" and i + 1 < length and text[i + 1] == "/":
            end = text.find("\n", i)
            i = length if end == -1 else end + 1
            continue
        if ch in "{}":
            yield (ch, ch)
            i += 1
            continue
        if ch == '"':
            i += 1
            buf = []
            while i < length:
                current = text[i]
                if current == "\\" and i + 1 < length:
                    nxt = text[i + 1]
                    escapes = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}
                    buf.append(escapes.get(nxt, nxt))
                    i += 2
                    continue
                if current == '"':
                    i += 1
                    break
                buf.append(current)
                i += 1
            yield ("str", "".join(buf))
            continue
        start = i
        while i < length and text[i] not in ' \t\r\n{}"':
            i += 1
        yield ("str", text[start:i])


def parse_vdf(text):
    tokens = iter(list(_tokenize(text)))

    def parse_object():
        result = {}
        while True:
            try:
                kind, value = next(tokens)
            except StopIteration:
                return result
            if kind == "}":
                return result
            if kind != "str":
                continue
            key = value
            try:
                next_kind, next_value = next(tokens)
            except StopIteration:
                result[key] = ""
                return result
            if next_kind == "{":
                result[key] = parse_object()
            elif next_kind == "str":
                result[key] = next_value
            elif next_kind == "}":
                result[key] = ""
                return result
        return result

    return parse_object()


def get_ci(mapping, key, default=None):
    if not isinstance(mapping, dict):
        return default
    target = key.lower()
    for current_key, value in mapping.items():
        if str(current_key).lower() == target:
            return value
    return default


def set_ci(mapping, key, value):
    target = key.lower()
    for current_key in list(mapping):
        if str(current_key).lower() == target:
            mapping[current_key] = value
            return value
    mapping[key] = value
    return value

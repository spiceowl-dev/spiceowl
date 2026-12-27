"""Read-only electrical view. Only complete, comment-hosted RNL records are candidates."""
import re

_COMMENT = re.compile(r'^([ \t]*(?://|\*)[ \t]*)(.*?)(\r\n|\n|\r|$)$')
_PACKAGE = re.compile(r'^([ \t]*)(.*?)(\r\n|\n|\r|$)$')
_START = re.compile(r'@RNL\b(?:\s*\([^{}]*\))?\s*\{', re.I)
_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|=>|[{}();,\[\]"]|@[\w-]+')
_GRAPHICS = set("""
    PLACE ORIENT WIRE ROUTE ROUTE-NET UNROUTE-NET ATTACH SET-SYMBOL DEFINE-SYMBOL
    PIN LINE POLYLINE POLYGON ARC CIRCLE ELLIPSE RECT RECTANGLE PATH POINT
    STYLE SET-STYLE DEFINE-STYLE LABEL ALIGN DISTRIBUTE ROTATE MIRROR
""".split())
_TEXT_STYLE = re.compile(r'(?:d[xy]|[xy]|size|halign|valign|font|color|angle|rotation|style)\s*=', re.I)
_POINT = re.compile(r'^(?:[%$][\w.-]+\s*=\s*)?\(\s*[-+.\d]+\s*,\s*[-+.\d]+\s*\)$')


def _split(text, delimiter):
    """Split only at the current level. Quoted text may contain punctuation and directives."""
    start = depth = 0
    for token in _TOKEN.finditer(text):
        value = token[0]
        if value in ('(', '[', '{'):
            depth += 1
        elif value in (')', ']', '}'):
            depth -= 1
        elif not depth and value == delimiter:
            yield text[start:token.start()].strip()
            start = token.end()
    yield text[start:].strip()


def _statement(statement, graphical):
    parts = []
    subject = ''
    for step in _split(statement, '=>'):
        verb = next((m for m in _TOKEN.finditer(step) if m[0].startswith('@')), None)
        if not verb:
            if _POINT.fullmatch(step):
                return ''
            parts.append(step)
            continue
        name = verb[0][1:].upper()
        target = step[:verb.start()].strip()
        if target:
            subject = target
        if name in _GRAPHICS:
            continue
        if name == 'TEXT':
            args = step[verb.end():].strip()
            if args.startswith('(') and args.endswith(')'):
                fields = list(_split(args[1:-1], ','))
                if (subject in graphical or _POINT.fullmatch(subject)
                        or re.fullmatch(r'"\$\{(?:name|model|value|net)\}"', fields[0])):
                    continue
                plain = [f for f in fields if not _TEXT_STYLE.match(f)]
                if plain != fields:
                    step = step[:verb.end()] + '(' + ', '.join(plain) + ')'
        if not parts and not target and subject:
            step = subject + ' ' + step
        parts.append(step)
    return ' => '.join(parts)


def _body(text):
    statements = [s for s in _split(text, ';') if s]
    graphical = set()
    for statement in statements:
        match = re.match(r'(%[\w.-]+)\s*=\s*(.*)', statement, re.S)
        if match and (_POINT.fullmatch(match[2]) or re.search(r'@(?:WIRE|ATTACH|DEFINE-SYMBOL)\b', match[2])):
            graphical.add(match[1])
    kept = [_statement(s, graphical) for s in statements]
    if kept == statements:
        return text
    return '; '.join(s for s in kept if s)


def electrical_text(text, *, package=False):
    """Keep untouched source verbatim, including line endings, notes and incomplete drafts."""
    output, lines = [], text.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        pattern = _PACKAGE if package and not _COMMENT.fullmatch(lines[i]) else _COMMENT
        first = pattern.fullmatch(lines[i])
        start = first and _START.match(first[2])
        if not start:
            output.append(lines[i])
            i += 1
            continue
        begin, depth, body = i, 1, []
        while i < len(lines):
            line = pattern.fullmatch(lines[i])
            if not line or (i > begin and _START.match(line[2])):
                break
            chunk = line[2][start.end():] if i == begin else line[2]
            i += 1
            for token in _TOKEN.finditer(chunk):
                if token[0] == '"':
                    break
                if token[0] == '{':
                    depth += 1
                elif token[0] == '}':
                    depth -= 1
                    if depth == 0:
                        break
            else:
                body.append(chunk)
                continue
            break
        if depth or chunk[token.end():].strip():
            output.extend(lines[begin:i])
            continue
        body.append(chunk[:token.start()])
        original = '\n'.join(body)
        result = _body(original)
        if result == original:
            output.extend(lines[begin:i])
        elif result:
            prefix = first[1]
            continuation = (first[3] or '\n') + prefix
            output.append(prefix + start[0] + ' ' + result.replace('\n', continuation) + ' }' + line[3])
    return ''.join(output)

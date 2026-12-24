"""What models write for bash, put into Windows PowerShell 5.1, the only shell of the MXC sandbox (mxc.py).

Models are told which shell it is, and still write `python - <<'EOF'`, `a && b` and `python -c "print(\\"x\\")"`: in one
conversation of a user 7 of 38 commands failed for that, and each cost a step. Git Bash does not run in the sandbox.

Only what PowerShell refuses in any case is touched, so nothing that worked can break. What is not understood
stays as it is: then the error comes as before, with a hint.
"""

import re
from collections.abc import Callable

Keep = Callable[[str, str], str]  # (text, suffix) -> the path of a file that has it, where commands can read

_HERE = re.compile(r"<<(?P<dash>-?)[ \t]*(?P<quote>['\"]?)(?P<tag>[A-Za-z_]\w*)(?P=quote)(?P<rest>[^\n]*)\n(?P<body>(?:.*\n)*?)[ \t]*(?P=tag)[ \t]*(?=\n|\Z)")
_PYTHON = re.compile(r"(?:.*[\\/])?(?:python[\d.]*|py)(?:\.exe)?", re.IGNORECASE)
_NODE = re.compile(r"(?:.*[\\/])?node(?:\.exe)?", re.IGNORECASE)
_SCRIPT = re.compile(r"(?P<program>(?<![\w./\\-])(?:python[\d.]*|py|node)(?:\.exe)?(?:[ \t]+-(?!c\b|e\b)\w+)*)[ \t]+(?P<flag>-c|-e)[ \t]+(?P<quote>['\"])", re.IGNORECASE)
_INTO = re.compile(r"(?P<how>>>?)[ \t]*(?P<file>\"[^\"\n]+\"|'[^'\n]+'|[^\s;&|<>]+)")
_VALUE = r"(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|\"']*)"
_VARIABLES = re.compile(rf"\s*(?:export[ \t]+(?P<only>(?:[A-Za-z_]\w*={_VALUE}[ \t]*)+)$|(?P<before>(?:[A-Za-z_]\w*={_VALUE}[ \t]+)+)(?=[^\s=]))")
_ONE = re.compile(rf"([A-Za-z_]\w*)=({_VALUE})")
# did it work? For a program its exit code says so, and $? is wrong if it has written to a redirected stderr
_WORKED = "$__q = $?; if ($null -ne $LASTEXITCODE) { $__ok = $LASTEXITCODE -eq 0 } else { $__ok = $__q }"

HEAD_TAIL = r"""
function __mc_lines($first, $words, $piped) {
  $n = 10; $files = @()
  for ($i = 0; $i -lt $words.Count; $i++) {
    $w = [string]$words[$i]
    if ($w -eq '-n') { $i++; $n = [int]$words[$i] } elseif ($w -match '^-n?(\d+)$') { $n = [int]$Matches[1] } else { $files += $w }
  }
  if ($files.Count) { $piped = @($files | ForEach-Object { Get-Content -LiteralPath $_ -Encoding UTF8 }) }
  if ($first) { $piped | Select-Object -First $n } else { $piped | Select-Object -Last $n }
}
function head { __mc_lines $true $args @($input) }
function tail { __mc_lines $false $args @($input) }
"""
# Remove-Item is refused in the sandbox now and then where .NET is not
REMOVE = r"""
function Remove-Item {
  [CmdletBinding()] param([Parameter(Position=0, ValueFromPipeline=$true)][string[]]$Path, [Parameter(ValueFromPipelineByPropertyName=$true)][Alias('PSPath')][string[]]$LiteralPath,
    [switch]$Recurse, [switch]$Force, [switch]$rf, [switch]$fr)
  process {
    $missing = $ErrorActionPreference
    if ($rf -or $fr) { $Recurse = $true; $Force = $true; $missing = 'SilentlyContinue' }
    $found = if ($LiteralPath) { $LiteralPath | ForEach-Object { Get-Item -LiteralPath $_ -Force -ErrorAction $missing } }
             else { $Path | ForEach-Object { Get-Item -Path $_ -Force -ErrorAction $missing } }
    foreach ($one in @($found)) {
      if ($null -eq $one) { continue }
      try { Microsoft.PowerShell.Management\Remove-Item -LiteralPath $one.FullName -Recurse:$Recurse -Force:$Force -ErrorAction Stop }
      catch {
        try { if ($one.PSIsContainer) { [IO.Directory]::Delete($one.FullName, [bool]$Recurse) } else { [IO.File]::Delete($one.FullName) } }
        catch { Write-Error -Message ('Remove-Item: ' + $_.Exception.Message) }
      }
    }
  }
}
"""
_USES = ((re.compile(r"(?:^|[|;\n{(])\s*(?:head|tail)\b"), HEAD_TAIL),
         (re.compile(r"(?:^|[|;\n{(&])\s*(?:Remove-Item|rm|del|rmdir|rd|ri|erase)\b(?![^|;\n]*-(?:Include|Exclude|Filter|WhatIf|Confirm|Stream)\w*)", re.IGNORECASE), REMOVE))


def translate(command: str, keep: Keep) -> str:
    """`command` as it can run there."""
    if re.search(r"@['\"][ \t]*\n", command):  # a here-string: somebody who knows PowerShell
        return command
    command = command.replace("\r\n", "\n")
    command = _scripts(_here_documents(command, keep), keep)
    parts = _statements(command)
    if parts is None:
        return command
    last = max((i for i, p in enumerate(parts) if p.strip(" \t\n;")), default=0)
    return "".join(_chain(p, i == last) for i, p in enumerate(parts))


def prelude(command: str) -> str:
    """Functions that this (translated) command needs."""
    return "".join(text for uses, text in _USES if uses.search(command))


def quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _run_file(program: str, path: str) -> str:
    """The call that runs a script as if it had come by -c: from the current folder, and with no double quotes, which get lost."""
    path = path.replace("\\", "/").replace("'", "\\'")
    if _NODE.fullmatch(program.split()[0].strip("\"'")):
        return f"{program} -e \"eval(require('fs').readFileSync('{path}','utf8'))\""
    return f"{program} -c \"exec(compile(open('{path}',encoding='utf-8').read(),'{path}','exec'))\""


def _here_documents(command: str, keep: Keep) -> str:
    at = 0
    while found := _HERE.search(command, at):
        start = _begin(command, found.start())
        body = found["body"]
        if found["dash"]:
            body = re.sub(r"^\t+", "", body, flags=re.MULTILINE)
        if not found["quote"]:
            if re.search(r"(?<!\\)(?:\$[\w({]|`)", body):  # bash would put something in there
                at = found.end()
                continue
            body = re.sub(r"\\([$`\\])", r"\1", body)
        new = None if start is None else _fed(command[start:found.start()].strip(), found["rest"].rstrip(), body, keep)
        if new is None:
            at = found.end()
            continue
        command, at = command[:start] + new + command[found.end():], start + len(new)
    return command


def _fed(program: str, rest: str, body: str, keep: Keep) -> str | None:
    """The call of `program` with this text as its input. rest: what stands behind the mark in the same line."""
    words = program.split()
    if not words:
        return None
    name = words[0].strip("\"'")
    if _PYTHON.fullmatch(name) or _NODE.fullmatch(name):
        flags = []
        while len(words) > 1 and re.fullmatch(r"-\w+", words[1]):
            flags.append(words.pop(1))
        if "-m" in flags or "-c" in flags or "-e" in flags or len(words) > 1 and words[1] != "-":
            return f"Get-Content -Raw -Encoding UTF8 {quoted(keep(body, '.txt'))} | {program}{rest}"
        suffix = ".js" if _NODE.fullmatch(name) else ".py"
        return " ".join([_run_file(" ".join([words[0], *flags]), keep(body, suffix)), *words[2:]]) + rest
    if name == "cat":
        said = program[len(words[0]):] + " " + rest
        into = _INTO.search(said)
        if into is None:
            return f"Get-Content -Raw -Encoding UTF8 {quoted(keep(body, '.txt'))}{rest}" if len(words) == 1 else None
        file, left = into["file"], (said[:into.start()] + said[into.end():]).strip()
        if left and not re.match(r"[;|&]", left) or file == "/dev/null":
            return None
        file = file if file[0] in "\"'" else f'"{file}"' if file[0] in "$~" else quoted(file)
        source = quoted(keep(body, ".txt"))
        if into["how"] == ">":
            return f"Copy-Item -LiteralPath {source} -Destination {file} -Force {left}".rstrip()
        place = f"$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath({file})"
        return f"[IO.File]::AppendAllText({place}, [IO.File]::ReadAllText({source})) {left}".rstrip()
    return f"Get-Content -Raw -Encoding UTF8 {quoted(keep(body, '.txt'))} | {program}{rest}"


def _scripts(command: str, keep: Keep) -> str:
    """python -c with double quotes in its text: PowerShell 5.1 loses them on the way to the program, or ends the text there."""
    at = 0
    while found := _SCRIPT.search(command, at):
        at = found.end()
        python = not found["program"].lower().startswith("node")
        if (found["flag"] == "-c") is not python:
            continue
        read = _single(command, at) if found["quote"] == "'" else _double(command, at)
        if read is None:
            continue
        body, end = read
        new = _run_file(found["program"], keep(body, ".py" if python else ".js"))
        command, at = command[:found.start()] + new + command[end:], found.start() + len(new)
    return command


def _single(text: str, at: int) -> tuple[str, int] | None:
    body = ""
    while at < len(text):
        if text.startswith(("'\\''", "''"), at):  # a quote within, as bash and as PowerShell write it
            body, at = body + "'", at + (4 if text[at + 1] == "\\" else 2)
        elif text[at] == "'":
            return (body, at + 1) if '"' in body and _ends(text, at + 1) else None
        else:
            body, at = body + text[at], at + 1
    return None


def _double(text: str, at: int) -> tuple[str, int] | None:
    begin, escaped = at, False
    while at < len(text):
        if text[at] == "`":
            return None  # as PowerShell wants it
        if text[at] == "\\" and text[at + 1:at + 2] in ('"', "\\"):
            escaped |= text[at + 1] == '"'
            at += 2
        elif text[at] == '"':
            return (re.sub(r"\\([\"\\$`])", r"\1", text[begin:at]), at + 1) if escaped and _ends(text, at + 1) else None
        else:
            at += 1
    return None


def _ends(text: str, at: int) -> bool:
    return at >= len(text) or text[at] in " \t\n;|&)}<>"


def _walk(text: str):
    """(position, character) of what is not in quotes, brackets or a comment."""
    quote, depth, at = "", 0, 0
    while at < len(text):
        ch = text[at]
        if quote:
            if ch == "`" and quote == '"':
                at += 1
            elif ch == quote:
                quote = ""
        elif ch == "`":
            at += 1
        elif ch in "'\"":
            quote = ch
        elif ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth -= 1
        elif ch == "#" and (at == 0 or text[at - 1] in " \t\n;"):
            at = text.find("\n", at)
            if at < 0:
                return
            continue
        elif depth == 0:
            yield at, ch
        at += 1
    if quote or depth:
        raise ValueError("not closed")


def _begin(text: str, end: int) -> int | None:
    """Where the command that ends here begins."""
    begin = 0
    try:
        for at, ch in _walk(text[:end]):
            if ch in ";\n|&":
                begin = at + 1
    except ValueError:
        return None
    return begin + len(text[begin:end]) - len(text[begin:end].lstrip())


def _statements(command: str) -> list[str] | None:
    """In one piece again if they are joined. None: it is not clear where they end."""
    parts, begin = [], 0
    try:
        for at, ch in _walk(command):
            if ch in ";\n" and not (ch == "\n" and re.search(r"(?:&&|\|\|?)[ \t]*$", command[begin:at])):
                parts.append(command[begin:at + 1])
                begin = at + 1
    except ValueError:
        return None
    return [*parts, command[begin:]]


def _chain(statement: str, last: bool) -> str:
    """a && b || c, from left to right as in bash."""
    parts, joins, begin, skip = [], [], 0, -1
    for at, ch in _walk(statement):
        if at > skip and ch in "&|" and statement[at:at + 2] == ch * 2:
            parts.append(statement[begin:at])
            joins.append(ch)
            begin = skip = at + 2
            skip = at + 1
    tail = statement[begin:]
    end = tail[len(tail.rstrip(" \t\n;")):]
    parts.append(tail[:len(tail) - len(end)])
    parts = [_with_variables(p) for p in parts]
    if not joins or not all(p.strip() for p in parts):
        return statement if not joins and parts[0] == tail[:len(tail) - len(end)] else "".join(p + j * 2 for p, j in zip(parts, [*joins, ""])) + end
    lines = [f"$global:LASTEXITCODE = $null; {_word(parts[0])}; {_WORKED}"]
    for join, part in zip(joins, parts[1:]):
        lines.append(f"if ({'$__ok' if join == '&' else '-not $__ok'}) {{ $global:LASTEXITCODE = $null; {_word(part)}; {_WORKED} }}")
    return "; ".join(lines) + ("" if last else "; $__ok = $null") + (end if end.strip(" \t") else end + "\n")


def _word(part: str) -> str:
    part = part.strip()
    return {"true": "$null", ":": "$null", "false": "Write-Error 'false' -ErrorAction SilentlyContinue"}.get(part, part)


def _with_variables(part: str) -> str:
    """A=1 B=2 program, and export A=1"""
    found = _VARIABLES.match(part)
    if found is None:
        return part
    said = found["only"] or found["before"]
    set_ = "; ".join(f"$env:{name} = {value if value[:1] == chr(34) else value if value[:1] == chr(39) else quoted(value)}" for name, value in _ONE.findall(said))
    return set_ if found["only"] else f"{set_}; {part[found.end():]}"

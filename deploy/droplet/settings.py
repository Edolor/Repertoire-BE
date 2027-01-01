#!/usr/bin/env python3
"""Turn the settings file people edit into the two files Docker reads.

/opt/repertoire/.env may quote values and spread one over several lines, as
the Google Drive key does. Docker's own reader would also take a "$" in a
password for a variable. So the values are read here and written out one to a
line, as they are:

  app.env      every setting
  gateway.env  only the model provider and its keys

Nothing is ever printed but setting names.
"""
import json
import os
import re
import sys

GATEWAY = {"ASSISTANT_PROVIDER", "OPENAI_API_KEY", "GOOGLE_API_KEY"}
ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "'": "'", "\\": "\\"}

SETTING = re.compile(
    r"""^[ \t]*(?:export[ \t]+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*
    (?:'(?P<single>(?:[^'\\]|\\.)*)'|"(?P<double>(?:[^"\\]|\\.)*)"|(?P<plain>[^\r\n]*))""",
    re.M | re.S | re.X,
)


def read(text):
    found, at = {}, 0
    while match := SETTING.search(text, at):
        at = match.end()
        if (value := match["single"]) is not None:
            value = re.sub(r"\\(['\\])", r"\1", value)
        elif (value := match["double"]) is not None:
            value = re.sub(r"\\(.)", lambda m: ESCAPES.get(m[1], m[0]), value, flags=re.S)
        else:
            value = re.sub(r"\s+#.*", "", match["plain"]).strip()
        if "\n" in value:
            try:
                value = json.dumps(json.loads(value))
            except ValueError:
                sys.exit(f"{match['name']} has several lines and is not JSON")
        found[match["name"]] = value
    return found


def write(path, values):
    handle = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w") as out:
        out.writelines(f"{name}={value}\n" for name, value in values.items())
    os.replace(path + ".new", path)


if __name__ == "__main__":
    source, folder = sys.argv[1:3]
    with open(source, encoding="utf-8-sig") as file:
        values = read(file.read())
    if not values:
        sys.exit(f"{source} has no settings in it")
    write(os.path.join(folder, "app.env"), values)
    write(os.path.join(folder, "gateway.env"), {k: v for k, v in values.items() if k in GATEWAY})
    print(f"{len(values)} settings read")

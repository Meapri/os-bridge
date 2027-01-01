"""build_zip.py OUTPUT MODULE:FUNCTION - packs os_bridge into one executable file.

Holds source and bytecode: Python cannot cache bytecode for zips, and compiling on every start
would cost more than most commands take. The bytecode only fits the Python it was built with; any
other version falls back to the source."""

import importlib.util
import io
import marshal
import os
import sys
import zipfile

output, entry = sys.argv[1:]
module, function = entry.split(":")
here = os.path.dirname(os.path.abspath(__file__))
package = os.path.join(here, "os_bridge")

files = {f"os_bridge/{name}": open(os.path.join(package, name), "rb").read() for name in sorted(os.listdir(package)) if name.endswith(".py")}
files["__main__.py"] = f"import sys\nfrom {module} import {function}\nsys.exit({function}())\n".encode()

EPOCH = (2026, 1, 1, 0, 0, 0)  # reproducible, and it has to match the bytecode header
buffer = io.BytesIO()
# ZIP_STORED avoids importing zlib and decompressing every module on every CLI invocation
with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as z:
    for name, data in files.items():
        z.writestr(zipfile.ZipInfo(name, EPOCH), data)
        code = compile(data, name, "exec", dont_inherit=True)
        # Header flag 0b01: hash-based and unchecked, so no timestamps are compared
        header = importlib.util.MAGIC_NUMBER + (1).to_bytes(4, "little") + importlib.util.source_hash(data)
        z.writestr(zipfile.ZipInfo(name + "c", EPOCH), header + marshal.dumps(code))

with open(output, "wb") as f:
    f.write(b"#!/usr/bin/python3 -IS\n" + buffer.getvalue())
os.chmod(output, 0o755)

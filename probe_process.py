"""Print the SHAPE of an app's process design: key names and value types, no values.

    python probe_process.py APP_ID VERSION
"""
import os
import re
import sys

import agent


def shape(node, depth=0, name="(top)"):
    pad = "  " * depth
    if isinstance(node, dict):
        print(f"{pad}{name}: object" + (f" ({len(node)} entries)" if any("::" in k for k in node) else ""))
        mapped = [v for k, v in node.items() if "::" in k]
        if mapped:  # keys are process::activity ids, so show one without its name
            shape(mapped[0], depth + 1, "<process::activity>")
        elif depth < 9:
            for key, value in node.items():
                shape(value, depth + 1, key)
    elif isinstance(node, list):
        print(f"{pad}{name}: list of {len(node)}")
        if node and depth < 9:
            shape(max(node, key=lambda n: len(str(n))), depth + 1, "[item]")
    else:
        print(f"{pad}{name}: {type(node).__name__}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    settings = agent.load_settings(required=("JOGET_BASE_URL", "JOGET_USERNAME", "JOGET_PASSWORD"))
    os.environ.update({k: v for k, v in settings.items() if k.startswith("JOGET_")})
    import server  # reads JOGET_* when imported

    app_id, version = sys.argv[1], sys.argv[2]
    try:
        shape(server._load_process(app_id, version))
    except RuntimeError as exc:
        print(exc)
        print("\nAddresses used by your process builder page:")
        page = server._request(server._fmt("process_page", app_id=app_id, version=version)).text
        # Only quoted strings that look like builder addresses, never page data.
        found = set(re.findall(r"""["']([^"'\s<>{}]*(?:process/|pbuilder|cbuilder/)[^"'\s<>{}]*)["']""", page))
        print("\n".join(sorted(found)) or f"none found (page is {len(page)} characters)")

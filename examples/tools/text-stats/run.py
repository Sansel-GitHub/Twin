import json
import sys


def main():
    text = json.load(sys.stdin)["input"]["text"]
    result = {
        "characters": len(text),
        "lines": len(text.splitlines()),
        "bytes": len(text.encode("utf-8")),
    }
    json.dump({"output": result}, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()

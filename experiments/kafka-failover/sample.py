"""Cut the first articles out of a Wikivoyage dump: python -I sample.py DUMP OUT COUNT

The dump is untrusted, so this copies lines and parses nothing.
"""

import bz2
import sys
from pathlib import Path

LARGEST = 12_000  # Characters. The worker splits an article again for every message.


def main() -> None:
    dump, out, count = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
    with bz2.open(dump, "rt", encoding="utf-8") as lines, out.open("w", encoding="utf-8") as sample:
        page: list[str] = []
        begun = False
        for line in lines:
            if "<page>" in line:
                begun, page = True, []
            if not begun:
                sample.write(line)
                continue
            page.append(line)
            if "</page>" not in line:
                continue
            text = "".join(page)
            if "<ns>0</ns>" in text and "<redirect " not in text and 1_500 < len(text) < LARGEST:
                sample.write(text)
                count -= 1
                if count == 0:
                    break
        sample.write("</mediawiki>\n")


if __name__ == "__main__":
    main()

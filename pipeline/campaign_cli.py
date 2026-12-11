"""Standalone campaign inventory and deterministic calculation entry point."""

import argparse
import html as html_module
import json
import re
import sys
from pathlib import Path

from pipeline.campaign import build, discover
from pipeline.campaign_render import render_campaign
from pipeline import images
from pipeline.errors import PipelineError
from pipeline.textio import force_utf8_output


def existing_creatives(directory, result):
    """Reuse a previous embedded image only for the same post and source URLs."""
    try:
        old = json.loads((directory / 'report_data.json').read_text(encoding='utf-8'))
        html = (directory / 'Riport.html').read_text(encoding='utf-8')
    except (OSError, ValueError):
        return {}
    previous = {p['key']: p for p in old.get('posts', []) if isinstance(p, dict) and 'key' in p}
    current = {p['key']: p for p in result['posts']}
    found = {}
    pattern = r'<img\s+data-campaign-post="([^"]+)"\s+src="(data:image/(?:jpeg|png|webp);base64,[A-Za-z0-9+/=]+)"'
    for key, uri in re.findall(pattern, html):
        key = html_module.unescape(key)
        old_post, new_post = previous.get(key), current.get(key)
        if old_post and new_post and old_post.get('creatives') == new_post.get('creatives') and old_post.get('permalink') == new_post.get('permalink'):
            found[key] = uri
    return found


def main(argv=None):
    force_utf8_output()
    parser = argparse.ArgumentParser(prog="hello-campaign")
    parser.add_argument("directory", help="kampányprojekt mappa; input/ és campaign.yaml")
    parser.add_argument("--discover", action="store_true", help="hirdetések és posztok listája kiválasztáshoz")
    parser.add_argument("--validate", action="store_true", help="számítás és forrásellenőrzés fájlírás nélkül")
    parser.add_argument("--out", help="a kampányadat JSON célútvonala")
    parser.add_argument("--html", help="a kampány HTML-riport célútvonala")
    parser.add_argument("--variant", choices=["full", "essentials"], help="a kimenet változata")
    parser.add_argument("--offline", action="store_true", help="kreatívok letöltése nélkül")
    args = parser.parse_args(argv)
    directory = Path(args.directory)
    if not (directory / "input").is_dir():
        print("HIBA: Hiányzik az input/ mappa.", file=sys.stderr)
        return 1
    try:
        result = discover(directory) if args.discover else build(directory)
    except PipelineError as error:
        print(f"HIBA: {error}", file=sys.stderr)
        return 1
    if args.discover or args.validate:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    output = json.dumps(result, ensure_ascii=False, indent=2)
    target = Path(args.out or directory / "report_data.json")
    narrative_path = directory / "narrative.json"
    try:
        narrative = json.loads(narrative_path.read_text(encoding="utf-8")) if narrative_path.is_file() else {}
        translations_path = directory / 'caption-translations.json'
        translations = json.loads(translations_path.read_text(encoding='utf-8')) if translations_path.is_file() else {}
        if not isinstance(translations, dict) or any(not isinstance(value, dict) or not isinstance(value.get('source'), str) or not isinstance(value.get('translation'), str) for value in translations.values()):
            raise PipelineError('A caption-translations.json formátuma hibás.')
        html = render_campaign(result, narrative, cache_dir=directory / ".image-cache",
                               fetcher=(lambda url: b"") if args.offline else images.fetch,
                               variant=args.variant, caption_translations=translations,
                               existing_images=existing_creatives(directory, result))
    except (PipelineError, ValueError) as error:
        print(f"HIBA: {error}", file=sys.stderr)
        return 1
    html_target = Path(args.html or directory / "Riport.html")
    target.write_text(output, encoding="utf-8")
    html_target.write_text(html, encoding="utf-8")
    print(f"→ {target}\n→ {html_target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

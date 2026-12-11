"""Offline-capable HTML rendering of a standalone campaign report."""

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from pipeline import images
from pipeline import i18n
from pipeline.post_details import card as post_card
from pipeline.assets import TEMPLATES, logo, stylesheet
from pipeline.errors import NarrativeError
from pipeline.render import _number


NARRATIVE_KEYS = ("executive_summary", "what_worked", "what_didnt_work", "next_steps")


def check_narrative(narrative):
    narrative = narrative or {}
    if not isinstance(narrative, dict):
        raise NarrativeError("A kampány narratívája mezőnkénti JSON-objektum legyen.")
    for key, value in narrative.items():
        if key not in NARRATIVE_KEYS or not isinstance(value, str):
            raise NarrativeError(f"Ismeretlen vagy nem szöveges kampánynarratíva: {key}")
        if any(character.isdigit() for character in value):
            raise NarrativeError(
                f"A(z) {key} narratívában kézzel írt szám szerepel. "
                "A számok a lezárt adatblokkokban maradnak; a szövegben fogalmazz számjegyek nélkül."
            )
    return narrative


def _chunks(items, size):
    return [items[index:index + size] for index in range(0, len(items), size)]


def _english_warning(value):
    fixed = {
        'A kampányhoz a menedzser szerint nem tartozott fizetett terjesztés; az ismert összértékeket organikusként is megjelenítjük.': 'The manager confirmed there was no paid distribution; known totals are also presented as organic.',
        'ZoomSphere Performance: a posztpillanatkép nem havi mérési ablak; az elérések nem összegezhetők.': 'ZoomSphere Performance: post snapshots are not monthly measurement windows; reach figures cannot be added together.',
        'Az eltérő források miatt egyes posztmérőszámokat a metric-exclusions.json alapján kihagytunk; a források változatlanok.': 'Some post metrics were excluded because sources differ; the original sources remain unchanged.',
        'Egyes posztokhoz nincs Meta Tartalom export; a teljesítményük ismeretlen, nem nulla.': 'Some posts have no Meta Content export; their performance is unknown, not zero.',
        'A posztok a publikálás hónapjához vannak sorolva; a Meta Tartalom export teljesítménye lekéréskori pillanatkép, nem havi interakcióösszeg.': 'Posts are grouped by publication month; Meta Content performance is a snapshot at extraction, not a monthly interaction total.',
        'Egyes posztoknál a Meta és a ZoomSphere pillanatképe eltér, vagy nem összevethető; a részletes forrásjelzések a riportadatokban szerepelnek.': 'For some posts, Meta and ZoomSphere snapshots differ or cannot be compared; detailed source information is retained in the report data.',
    }
    if value in fixed:
        return fixed[value]
    if value.endswith(': nem használtuk, mert nem lett hirdetés kiválasztva.'):
        return value.split(':', 1)[0] + ': not used because no ad was selected.'
    return 'Source note (original): ' + value


def render_campaign(data, narrative=None, cache_dir=None, fetcher=images.fetch, variant=None, caption_translations=None, existing_images=None):
    narrative = check_narrative(narrative)
    selected_variant = variant or data["meta"]["variant"]
    if selected_variant not in ("full", "essentials"):
        raise NarrativeError("Ismeretlen kampányriport-változat.")
    cache = Path(cache_dir or ".image-cache")
    posts = list(data["posts"])
    if selected_variant == "essentials":
        # No invented ranking: measured interactions only, otherwise chronology.
        posts = sorted(posts, key=lambda post: (
            post["metrics_measured"],
            sum(post.get(key) or 0 for key in ("reactions", "comments", "shares", "saves")),
            post["published"],
        ), reverse=True)[:3]
    rendered_posts = []
    language = data['meta'].get('language', 'hu')
    stale_translations = []
    for post in posts:
        row = dict(post)
        if language == 'en' and row.get('key') in (caption_translations or {}):
            translation = caption_translations[row['key']]
            if isinstance(translation, dict) and translation.get('source') == row.get('caption'):
                row['caption'] = translation.get('translation') or row['caption']
            else:
                stale_translations.append(row['key'])
        row['detail_card'] = post_card(row, data.get('manual'), data['meta'].get('currency'))
        if row.get('key') in (existing_images or {}):
            row['image'], row['creative_recovery'] = existing_images[row['key']], 'existing embedded creative'
        else:
            row["image"], row["creative_recovery"] = images.thumbnail(
                row.get("creatives"), row.get("permalink", ""), cache, fetcher
            )
        rendered_posts.append(row)
    ad_rows = data["ads"] if selected_variant == "full" else data["ads"][:5]
    monthly = [{"month": month, **values} for month, values in data["monthly"].items()]
    environment = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html", "j2"]),
    )
    environment.filters["num"] = lambda value, digits=0: _number(value, digits, language)
    environment.filters["money"] = lambda value: _number(value, 2, language)
    # Keep every detailed warning in report_data.json; avoid turning a long
    # campaign with many mismatched snapshots into dozens of warning pages.
    warnings = []
    snapshot_notes = []
    for warning in data['warnings']:
        if 'eltérő Meta és ZoomSphere pillanatkép' in warning or 'bontása nem vethető össze' in warning:
            snapshot_notes.append(warning)
        else:
            warnings.append(warning)
    if snapshot_notes:
        warnings.append('Egyes posztoknál a Meta és a ZoomSphere pillanatképe eltér, vagy nem összevethető; a részletes forrásjelzések a riportadatokban szerepelnek.')
    if language == 'en':
        warnings = [_english_warning(warning) for warning in warnings]
        if stale_translations:
            warnings.append('Some post captions changed after translation; the original captions are shown until their translations are reviewed: ' + ', '.join(stale_translations))
    return environment.get_template("campaign.en.html.j2" if language == 'en' else "campaign.html.j2").render(
        data=data,
        narrative=narrative,
        variant=selected_variant,
        monthly_pages=_chunks(monthly, 6),
        unallocated_pages=_chunks(data["unallocated_ads"], 7),
        ad_pages=_chunks(ad_rows, 3),
        post_pages=_chunks(rendered_posts, 3),
        kpi_pages=_chunks(data["kpis"], 6),
        warning_pages=_chunks(warnings, 7),
        css=stylesheet(),
        campaign_fixes_css=(TEMPLATES / "campaign-fixes.css").read_text(encoding="utf-8"),
        logo_lockup=logo("hello-lockup"),
        t=i18n.strings(language),
        post_metrics_js=(TEMPLATES / "post-metrics.js").read_text(encoding="utf-8"),
    )

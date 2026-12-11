import json
import io
import shutil

import pytest
from PIL import Image

from pipeline.campaign import build, discover
from pipeline.campaign_cli import main
from pipeline.campaign_render import render_campaign
from pipeline.errors import PipelineError


def _project(tmp_path, ads_windows):
    directory = tmp_path / "campaign"
    inputs = directory / "input"
    inputs.mkdir(parents=True)
    (directory / "campaign.yaml").write_text(
        "campaign:\n"
        "  title: Back to School\n"
        "  start: '2026-08-01'\n"
        "  end: '2026-09-30'\n"
        "  variant: full\n"
        "  ads: [BTS Meta]\n"
        "  posts: ['facebook:200']\n"
        "  kpis:\n"
        "    - label: Regisztráció\n"
        "      target: '500'\n"
        "      actual: '420'\n",
        encoding="utf-8",
    )
    for index, (start, end, spend) in enumerate(ads_windows, 1):
        (inputs / f"ads-{index}.csv").write_text(
            "Kampány neve,Eredmény jelzése,Elérés,Megjelenések,Jelentés kezdete,"
            "Jelentés vége,Elköltött összeg (HUF),Hivatkozáskattintások\n"
            f"BTS Meta,reach,100,200,{start},{end},{spend},5\n"
            f"Nem ide tartozik,reach,999,999,{start},{end},999,99\n",
            encoding="utf-8",
        )
    (inputs / "scheduler.csv").write_text(
        "Datetime,PostType,FacebookPostIDs,InstagramPostIDs,FacebookSources,"
        "FacebookMessage,FacebookPublicPermalinks\n"
        '"15.08.2026 - 11:00 AM",image,100_200,,"Mammut (oldal)",Iskolakezdés,https://facebook.com/200\n',
        encoding="utf-8",
    )
    return directory


def test_multimonth_campaign_has_cumulative_and_monthly_metrics_without_summing_reach(tmp_path):
    path = _project(tmp_path, [("2026-08-01", "2026-08-31", 100),
                              ("2026-09-01", "2026-09-30", 300)])
    candidates = discover(path)
    assert {item["name"] for item in candidates["ads"]} == {"BTS Meta", "Nem ide tartozik"}
    assert candidates["posts"][0]["key"] == "facebook:200"

    result = build(path)
    assert result["summary"]["spend"] == 400
    assert result["summary"]["impressions"] == 400
    assert result["summary"]["reach"] is None
    assert result["summary"]["accuracy"] == "export_window"
    assert result["monthly"]["2026-08"]["spend"] == 100
    assert result["monthly"]["2026-09"]["spend"] == 300
    assert result["monthly"]["2026-08"]["posts"] == 1
    assert result["kpis"][0]["actual"] == "420"
    assert result["posts"][0]["reach"] is None
    assert "ismeretlen, nem nulla" in " ".join(result["warnings"])
    json.dumps(result, ensure_ascii=False)


def test_performance_supplement_populates_campaign_card_without_replacing_meta(tmp_path):
    path = _project(tmp_path, [('2026-08-01', '2026-08-31', 100)])
    (path / 'input' / 'performance.csv').write_text(
        'postId,network,postType,datePublished,Reach,Views,Likes,Comments,Shares,Post Saves,Followers Gained,Organic Views,Views From Ads,thumbnail\n'
        '100_200,FACEBOOK,image,2026-08-15,100,120,10,2,1,,3,90,30,https://example.com/image.jpg\n', encoding='utf-8')
    result = build(path)
    assert result['posts'][0]['details']['followers'] == 3
    assert result['posts'][0]['views'] == 120
    assert result['posts'][0]['creatives'] == ['https://example.com/image.jpg']
    html = render_campaign(result, cache_dir=path / '.images', fetcher=lambda url: b'')
    assert 'ZoomSphere Performance' in html
    assert 'Megtekintések hirdetésből' in html


def test_campaign_post_links_only_selected_boost_spend_and_keeps_reach_windows(tmp_path):
    path = _project(tmp_path, [('2026-08-01', '2026-08-31', 100),
                              ('2026-09-01', '2026-09-30', 300)])
    for file in [path / 'campaign.yaml', *list((path / 'input').glob('ads-*.csv'))]:
        file.write_text(file.read_text(encoding='utf-8').replace('BTS Meta', 'Bejegyzés: Iskolakezdés'), encoding='utf-8')
    config = path / 'campaign.yaml'
    config.write_text(config.read_text(encoding='utf-8').replace('[Bejegyzés: Iskolakezdés]', "['Bejegyzés: Iskolakezdés']"), encoding='utf-8')
    data = build(path)
    paid = data['posts'][0].get('paid') or {}
    assert paid.get('spend') == 400
    assert paid.get('reach') is None  # Unique reach is NOT 100 + 100.
    assert paid.get('windows') == ['2026-08-01 – 2026-08-31', '2026-09-01 – 2026-09-30']
    html = render_campaign(data, cache_dir=path / '.images', fetcher=lambda url: b'')
    assert 'post-metrics-table' in html
    assert 'Követőszerzés' in html


def test_cross_month_ads_go_to_unallocated_not_an_arbitrary_month(tmp_path):
    path = _project(tmp_path, [("2026-08-20", "2026-09-10", 240)])
    result = build(path)
    assert result["summary"]["spend"] == 240
    assert result["monthly"]["2026-08"]["spend"] == 0
    assert result["monthly"]["2026-08"]["ads_measured"] is False
    assert result["missing_ad_months"] == ["2026-08", "2026-09"]
    assert len(result["unallocated_ads"]) == 1


def test_overlapping_ads_exports_are_rejected(tmp_path):
    path = _project(tmp_path, [("2026-08-01", "2026-08-20", 100),
                              ("2026-08-15", "2026-08-31", 200)])
    with pytest.raises(PipelineError, match="Átfedő"):
        build(path)


def test_selected_missing_post_is_rejected(tmp_path):
    path = _project(tmp_path, [("2026-08-01", "2026-08-31", 100)])
    config = path / "campaign.yaml"
    config.write_text(config.read_text(encoding="utf-8").replace("facebook:200", "instagram:404"), encoding="utf-8")
    with pytest.raises(PipelineError, match="instagram:404"):
        build(path)


def test_campaign_cli_discovers_and_writes_json(tmp_path, capsys):
    path = _project(tmp_path, [("2026-08-01", "2026-08-31", 100)])
    assert main([str(path), "--discover"]) == 0
    assert "facebook:200" in capsys.readouterr().out
    target = tmp_path / "result.json"
    html = tmp_path / "Riport.html"
    assert main([str(path), "--out", str(target), "--html", str(html), "--offline"]) == 0
    assert json.loads(target.read_text(encoding="utf-8"))["meta"]["title"] == "Back to School"
    markup = html.read_text(encoding="utf-8")
    assert "Back to School" in markup and "Kiemelt mutatók" in markup
    assert "data:image/svg+xml;base64," in markup
    assert markup.count('class="page') >= 6


def test_narrative_rejects_literal_digits_without_damaging_previous_report(tmp_path, capsys):
    path = _project(tmp_path, [("2026-08-01", "2026-08-31", 100)])
    (path / "narrative.json").write_text('{"executive_summary": "1 rossz szám"}', encoding="utf-8")
    assert main([str(path), "--offline"]) == 1
    assert "kézzel írt szám" in capsys.readouterr().err
    assert not (path / "Riport.html").exists()


def test_selected_post_creative_is_embedded_in_standalone_html(tmp_path):
    path = _project(tmp_path, [("2026-08-01", "2026-08-31", 100)])
    scheduler = path / "input" / "scheduler.csv"
    text = scheduler.read_text(encoding="utf-8")
    scheduler.write_text(
        text.replace("FacebookPublicPermalinks", "FacebookPublicPermalinks,FacebookImages")
        .replace("https://facebook.com/200", "https://facebook.com/200,https://example.test/post.png"),
        encoding="utf-8",
    )
    buffer = io.BytesIO()
    Image.new("RGB", (32, 24), "red").save(buffer, format="PNG")
    html = render_campaign(build(path), cache_dir=tmp_path / "image-cache", fetcher=lambda url: buffer.getvalue())
    assert "data:image/jpeg;base64," in html
    assert "data:image/svg+xml;base64," not in html


def test_identical_scheduler_copy_does_not_duplicate_selected_post(tmp_path):
    path = _project(tmp_path, [("2026-08-01", "2026-08-31", 100)])
    shutil.copyfile(path / 'input/scheduler.csv', path / 'input/another-name.csv')
    result = build(path)
    assert result['summary']['posts'] == 1


def test_conflicting_content_snapshots_cannot_silently_overwrite(tmp_path):
    path = _project(tmp_path, [("2026-08-01", "2026-08-31", 100)])
    header = 'Bejegyzésazonosító,Elérés,Megtekintések,Állandó hivatkozás,Közzététel időpontja,Reakciók\n'
    for name, reach in [('first.csv', 100), ('second.csv', 200)]:
        (path / 'input' / name).write_text(header + f'200,{reach},300,https://facebook.com/200,08/15/2026 11:00,10\n', encoding='utf-8')
    with pytest.raises(PipelineError, match='eltérő.*pillanatkép'):
        build(path)


def test_broken_first_creative_recovers_second_or_permalink(tmp_path):
    from pipeline.images import thumbnail, PLACEHOLDER
    buffer = io.BytesIO()
    Image.new('RGB', (32, 24), 'blue').save(buffer, format='PNG')
    def fetch(url):
        if url.endswith('/broken.jpg'):
            return b'not an image'
        if 'instagram.com/p/' in url:
            return b"<meta content='https://example.test/good.jpg' property='og:image'>"
        return buffer.getvalue()
    image, _ = thumbnail(['https://example.test/broken.jpg', 'https://example.test/good.jpg'], '', tmp_path, fetch)
    assert image != PLACEHOLDER
    image, reason = thumbnail(['https://example.test/broken.jpg'], 'https://instagram.com/p/test/', tmp_path, fetch)
    assert image != PLACEHOLDER and 'pótolva' in reason


def test_selected_stories_with_partial_meta_and_performance_keep_measured_fields(tmp_path):
    path = _project(tmp_path, [])
    config = path / 'campaign.yaml'
    config.write_text(config.read_text(encoding='utf-8').replace('ads: [BTS Meta]', 'ads: []'), encoding='utf-8')
    (path / 'input' / 'scheduler.csv').write_text(
        'Datetime,PostType,FacebookPostIDs,InstagramPostIDs,FacebookSources,FacebookMessage,FacebookPublicPermalinks\n'
        '"15.08.2026 - 11:00 AM",story,100_200,,"Mammut (oldal)",Story,https://facebook.com/200\n', encoding='utf-8')
    (path / 'input' / 'performance.csv').write_text(
        'postId,network,postType,datePublished,Reach,Views,Likes,Comments,Shares,Organic Reach\n'
        '100_200,FACEBOOK,story,2026-08-15,,30,,0,,\n', encoding='utf-8')
    result = build(path)
    post = result['posts'][0]
    assert post['views'] == 30 and post['comments'] == 0
    assert post['reach'] is None and post['reactions'] is None
    assert result['summary']['spend'] is None and result['summary']['impressions'] is None
    html = render_campaign(result, cache_dir=path / '.images', fetcher=lambda url: b'')
    assert 'Hirdetési megjelenés' not in html and 'Meta-költés' not in html
    assert 'data-post-field="all.views"' in html


def test_explicit_exclusions_remain_missing_without_changing_original_export(tmp_path):
    path = _project(tmp_path, [])
    config = path / 'campaign.yaml'
    config.write_text(config.read_text(encoding='utf-8').replace('ads: [BTS Meta]', 'ads: []'), encoding='utf-8')
    source = path / 'input' / 'performance.csv'
    source.write_text('postId,network,postType,datePublished,Reach,Views,Likes,Comments,Shares\n'
                      '100_200,FACEBOOK,image,2026-08-15,100,120,10,2,1\n', encoding='utf-8')
    original = source.read_bytes()
    (path / 'metric-exclusions.json').write_text('{"facebook:200":["views","reach"]}', encoding='utf-8')
    data = build(path)
    assert data['posts'][0]['views'] is None and data['posts'][0]['reach'] is None
    assert data['posts'][0]['reactions'] == 10 and source.read_bytes() == original
    assert 'views' in data['posts'][0]['details']['missing_totals']
    assert 'metric-exclusions.json' in ' '.join(data['warnings'])
    assert 'data-post-field="all.views"' in render_campaign(data, cache_dir=path / '.images', fetcher=lambda url: b'')


def test_invalid_unselected_ads_export_does_not_block_content_only_report(tmp_path):
    path = _project(tmp_path, [])
    config = path / 'campaign.yaml'
    config.write_text(config.read_text(encoding='utf-8').replace('ads: [BTS Meta]', 'ads: []'), encoding='utf-8')
    (path / 'input' / 'broken-ads.csv').write_text(
        'Kampány neve,Elköltött összeg (HUF),Jelentés kezdete,Jelentés vége\n'
        'unused,10,2026-08-01,2026-08-31\n', encoding='utf-8')
    data = build(path)
    assert data['summary']['ad_rows'] == 0
    assert data['summary']['spend'] is None


def test_organic_only_is_explicit_and_keeps_unknowns(tmp_path):
    path = _project(tmp_path, [])
    config = path / 'campaign.yaml'
    config.write_text(config.read_text().replace('ads: [BTS Meta]', 'ads: []\n  organic_only: true'))
    (path / 'input' / 'performance.csv').write_text(
        'postId,network,postType,datePublished,Reach,Views,Likes,Comments,Shares\n'
        '100_200,FACEBOOK,image,2026-08-15,100,120,10,,1\n', encoding='utf-8')
    result = build(path)
    post = result['posts'][0]
    assert post['details']['organic']['reach'] == 100
    assert post['details']['organic_views'] == 120
    assert 'comments' not in post['details']['organic']
    assert result['meta']['organic_only'] is True


def test_captionless_story_is_labeled_as_story(tmp_path):
    path = _project(tmp_path, [])
    config = path / 'campaign.yaml'
    config.write_text(config.read_text().replace('ads: [BTS Meta]', 'ads: []'))
    sched = path / 'input' / 'scheduler.csv'
    sched.write_text(sched.read_text().replace(',image,100_200,', ',story,100_200,').replace(',Iskolakezdés,', ',,'))
    result = build(path)
    assert result['posts'][0]['post_type'] == 'story'
    html = render_campaign(result, cache_dir=path / '.images', fetcher=lambda url: b'')
    assert 'A poszt szövege nincs az exportban.' not in html
    assert 'Történet' in html


def test_english_campaign_regeneration_keeps_translated_caption_and_manual_review(tmp_path):
    import hashlib
    path = _project(tmp_path, [])
    config = path / 'campaign.yaml'
    config.write_text(config.read_text().replace('ads: [BTS Meta]', 'ads: []\n  language: en'))
    (path / 'caption-translations.json').write_text(json.dumps({'facebook:200': {'source': 'Iskolakezdés', 'translation': 'Back to school'}}))
    (path / 'narrative.json').write_text(json.dumps({'executive_summary': 'Edited by the manager.', 'what_worked': '', 'next_steps': ''}))
    key = 'pm_' + hashlib.sha256(b'facebook:200').hexdigest()[:16] + '_all_reach'
    (path / 'review.json').write_text(json.dumps({'manual': {key: 123}}))
    assert main([str(path), '--offline']) == 0
    data = json.loads((path / 'report_data.json').read_text())
    assert data['meta']['language'] == 'en'
    assert 'Back to school' in (path / 'Riport.html').read_text()
    assert 'Edited by the manager.' in (path / 'Riport.html').read_text()
    assert '<html lang="en">' in (path / 'Riport.html').read_text()
    assert 'data-post-value="123"' in (path / 'Riport.html').read_text()
    assert 'Related posts' in (path / 'Riport.html').read_text()
    assert main([str(path), '--offline', '--variant', 'essentials', '--html', str(path / 'short.html')]) == 0
    assert 'Back to school' in (path / 'short.html').read_text()
    (path / 'caption-translations.json').write_text(json.dumps({'facebook:200': {'source': 'Old caption', 'translation': 'Stale translation'}}))
    assert main([str(path), '--offline']) == 0
    assert 'Stale translation' not in (path / 'Riport.html').read_text()
    assert 'Iskolakezdés' in (path / 'Riport.html').read_text()


def test_regeneration_preserves_existing_creatives_when_the_remote_image_expires(tmp_path):
    path = _project(tmp_path, [])
    cfg = path / 'campaign.yaml'
    cfg.write_text(cfg.read_text().replace('ads: [BTS Meta]', 'ads: []'))
    scheduler = path / 'input' / 'scheduler.csv'
    scheduler.write_text(scheduler.read_text().replace('FacebookPublicPermalinks', 'FacebookPublicPermalinks,FacebookImages').replace('https://facebook.com/200', 'https://facebook.com/200,https://example.test/creative.jpg'))
    data = build(path)
    buf = io.BytesIO(); Image.new('RGB', (32, 24), 'blue').save(buf, format='PNG')
    old = render_campaign(data, cache_dir=tmp_path / 'old-cache', fetcher=lambda url: buf.getvalue())
    (path / 'Riport.html').write_text(old)
    (path / 'report_data.json').write_text(json.dumps(data))
    assert main([str(path), '--offline']) == 0
    assert 'data:image/jpeg;base64,' in (path / 'Riport.html').read_text()
    scheduler.write_text(scheduler.read_text().replace('creative.jpg', 'another.jpg'))
    assert main([str(path), '--offline']) == 0
    assert 'data:image/jpeg;base64,' not in (path / 'Riport.html').read_text()


@pytest.mark.parametrize('language,worked,weak,next_step', [
    ('hu', 'Mi működött?', 'Mi nem működött?', 'Következő lépések'),
    ('en', 'What worked?', 'What did not work?', 'Next steps'),
])
def test_essentials_keeps_all_three_editable_findings(tmp_path, language, worked, weak, next_step):
    path = _project(tmp_path, [])
    cfg = path / 'campaign.yaml'
    cfg.write_text(cfg.read_text().replace('ads: [BTS Meta]', f'ads: []\n  language: {language}'))
    narrative = {'executive_summary': 'Summary', 'what_worked': 'Worked',
                 'what_didnt_work': 'Weaker result', 'next_steps': 'Next'}
    html = render_campaign(build(path), narrative, cache_dir=path / '.images', fetcher=lambda url: b'', variant='essentials')
    assert all(x in html for x in (worked, weak, next_step, 'Weaker result'))
    for key in ('what_worked', 'what_didnt_work', 'next_steps'):
        assert f'data-campaign-narrative="{key}"' in html

"""Semantic extraction for permitted Mudah detail pages."""

import json
import re
from collections import Counter
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from .actor_core import Page, clean, link_url, meta
from .products import element_value, json_objects, preferred_image, scalar

MUDAH_PAGE_HOSTS = frozenset({"mudah.my", "www.mudah.my"})
MUDAH_IMAGE_HOSTS = frozenset({"cdn.rnudah.com", "img.rnudah.com"})
MUDAH_DETAIL_FIELDS = ("description", "location", "category", "subcategory", "published_at", "brand", "model")

LABELS = {
    "location": "location", "lokasi": "location",
    "category": "category", "kategori": "category",
    "subcategory": "subcategory", "sub category": "subcategory", "subkategori": "subcategory",
    "brand": "brand", "jenama": "brand", "model": "model",
    "published": "published_at", "posted": "published_at", "listed": "published_at",
    "date listed": "published_at", "date posted": "published_at",
}
DESCRIPTION_HEADINGS = {"description", "deskripsi", "keterangan", "penerangan"}
UNSPECIFIED = {"-", "–", "—", "n/a", "not specified", "unknown", "tidak dinyatakan"}
DESCRIPTION_CONTROLS = {"read more", "show more", "read less", "baca lagi", "lihat lagi", "see more"}
DETAIL_BOUNDARIES = set(LABELS) | {"price", "harga", "condition", "keadaan", "view number", "chat", "mudah safety tip"}
POSTING_STAMP = re.compile(
    r"\b(?:Today|Yesterday|Hari ini|Semalam|\d{1,2}\s+[A-Za-z]{3,9}(?:\s+\d{4})?)\s+\d{1,2}:\d{2}\b",
    re.IGNORECASE,
)
PHOTO_LABEL = re.compile(r"\bphoto \d+ of \d+\b|^carousel image(?: selected)?$", re.IGNORECASE)
PAGE_NUMBER = re.compile(r"(?:go to page |page )?([1-9][0-9]{0,4})$", re.IGNORECASE)
PAGER = 'nav,ul,ol,[role=navigation],[class*="pagination" i],[data-testid*="pagination" i]'
NEXT_LABELS = {"next", "next page", "go to next page", "seterusnya", "halaman seterusnya"}


def label(text: str) -> str:
    return re.sub(r"[-\s]+", " ", text.strip().rstrip(":")).casefold()


def mudah_pagination(page: Page, diagnostics: Counter) -> list[str]:
    source = urlsplit(page.url)
    route = source.path.rstrip("/")
    if not route.endswith(("-for-sale", "/for-sale", "/all")):
        return []
    query = parse_qsl(source.query, keep_blank_values=True)
    # "o" is Mudah's public listing page number. Use it only when the pager shows a continuation.
    page_numbers = [value for key, value in query if key == "o"]
    value = page_numbers[0] if page_numbers else "1"
    if len(page_numbers) > 1 or not re.fullmatch(r"[1-9][0-9]{0,4}", value):
        return []
    current = int(value)
    for group in page.soup.select(PAGER, limit=200):
        numbered = {}
        next_control = None
        previous = False
        selected = None
        for control in group.select('button,a,[role=button],[aria-current=page],li', limit=160):
            if control.name == "li" and control.select_one('button,a,[role=button],[aria-current=page]'):
                continue
            text = label(str(control.get("aria-label") or control.get_text(" ", strip=True)))
            item = control.find_parent("li")
            disabled = any(node and (node.has_attr("disabled") or node.get("aria-disabled") == "true")
                           for node in (control, item))
            if text in NEXT_LABELS:
                next_control = control if not disabled else None
            elif text in {"previous", "previous page", "sebelumnya"}:
                previous = True
            elif number := PAGE_NUMBER.fullmatch(text):
                index = int(number[1])
                if not disabled:
                    numbered[index] = control
                if control.get("aria-current") == "page" or (item and item.get("aria-current") == "page"):
                    selected = index
        if not numbered or not (next_control or previous or selected is not None):
            continue
        if selected is not None and selected != current:
            diagnostics["listing_pagination_mismatch"] += 1
            return []
        control = numbered.get(current + 1) or next_control
        if not control:
            continue
        for attribute in ("href", "data-href", "data-url"):
            reference = control.get(attribute)
            if not isinstance(reference, str) or not (url := link_url(page.url, reference)):
                continue
            target = urlsplit(url)
            if ((target.scheme, target.netloc, target.path.rstrip("/")) == (source.scheme, source.netloc, route)
                    and target.query != source.query):
                return [url]
            # An explicit destination outside the current listing route is never a numbered page.
            return []
        fields = [(key, item) for key, item in query if key != "o"]
        return [urlunsplit(source._replace(query=urlencode(fields + [("o", str(current + 1))])))]
    return []


def labeled_fields(root: Tag) -> dict:
    fields = {}
    labels = root.select("dt, th, [role=rowheader], label, p, span, div", limit=3500)
    for node in labels:
        value_node = node.find_next_sibling()
        if value_node is None or node.find(True):
            continue
        key = LABELS.get(label(node.get_text(" ", strip=True)))
        if not key or key in fields:
            continue
        value = clean(value_node.get_text(" ", strip=True)) or scalar(value_node.get("content"))
        if value and value.casefold() not in UNSPECIFIED and label(value) not in LABELS and len(value) <= 250:
            fields[key] = value
    return fields


def usable_description(text: str | None) -> str | None:
    if (text and text.casefold() not in UNSPECIFIED
            and label(text) not in DESCRIPTION_HEADINGS | DESCRIPTION_CONTROLS | DETAIL_BOUNDARIES):
        return text
    return None


def panel_description(panel: Tag) -> str | None:
    if panel.name in {"button", "a"} or panel.get("role") == "tab":
        return None
    words = [str(text).strip() for text in panel.stripped_strings
             if label(str(text)) not in DESCRIPTION_HEADINGS | DESCRIPTION_CONTROLS]
    return usable_description(clean(" ".join(words)) or scalar(panel.get("content")))


def description_text(root: Tag) -> str | None:
    for node in root.select('[itemprop~="description"],#description,#ad-description,'
                            '[data-testid*="description" i],[role=tabpanel][id*="description" i]', limit=40):
        if text := panel_description(node):
            return text
    heading_selector = 'h2,h3,h4,h5,[role=heading],[role=tab],button,a,dt,strong,span,p,div'
    for heading in root.select(heading_selector, limit=3500):
        if heading.name in {"strong", "span", "p", "div"} and heading.find(True):
            continue
        if label(heading.get_text(" ", strip=True)) not in DESCRIPTION_HEADINGS:
            continue
        controlled = heading.get("aria-controls") or heading.get("href")
        if isinstance(controlled, str) and controlled.startswith("#"):
            controlled = controlled[1:]
        panel = root.find(id=controlled) if isinstance(controlled, str) else None
        if panel and (text := panel_description(panel)):
            return text
        value = heading.find_next_sibling("dd") if heading.name == "dt" else None
        if value and (text := panel_description(value)):
            return text
        # A Description heading may be followed by the Specification tab before the text.
        text = []
        for node in heading.find_all_next(["h2", "h3", "h4", "h5", "p", "li", "div", "span", "dd"], limit=150):
            if heading in node.parents:
                continue
            if root not in node.parents:
                break
            if node.find(["h2", "h3", "h4", "h5", "p", "li", "div", "span", "dd"]):
                continue
            if not (value := clean(node.get_text(" ", strip=True))):
                continue
            key = label(value)
            if key in {"specification", "spesifikasi"} and not text:
                continue
            if node.name in {"h2", "h3", "h4", "h5"} or key in DETAIL_BOUNDARIES:
                break
            if node.find(["button", "script", "style"]) or node.find_parent(["button", "nav"]):
                continue
            if usable_description(value):
                text.append(value)
        if text and (description := usable_description(clean(" ".join(text)))):
            return description
    return None


def embedded_description(page: Page) -> str | None:
    identity = re.search(r"-(\d{5,})\.htm$", urlsplit(page.url).path)
    state = page.soup.select_one('script#__NEXT_DATA__[type="application/json"]')
    if not identity or not state:
        return None
    try:
        data = json.loads(state.get_text())
    except (ValueError, RecursionError):
        return None
    props = data.get("props") if isinstance(data, dict) else None
    listings = props.get("pageProps") if isinstance(props, dict) else None
    for node in json_objects(listings):
        keys = ("list_id", "listId", "ad_id", "adId")
        if not any(scalar(node.get(key)) == identity[1] for key in keys):
            continue
        for key in ("description", "ad_description", "adDescription"):
            value = node.get(key)
            if not isinstance(value, str):
                continue
            text = BeautifulSoup(value[:100000], "lxml").get_text(" ") if "<" in value else value
            if match := usable_description(clean(text)):
                return match
    return None


def metadata_description(page: Page, heading: Tag | None) -> str | None:
    canonical = page.provenance()["canonical_url"]
    reference = meta(page.soup, "og:url")
    target = link_url(page.url, reference) if reference else None
    if not target or target not in {page.url, canonical} or heading is None:
        return None
    name = clean(heading.get_text(" ", strip=True)) or ""
    text = usable_description(meta(page.soup, "og:description") or meta(page.soup, "description"))
    if text and label(text) != label(name) and not re.match(r"(?:buy and sell|buy & sell|find almost anything)\b", text, re.IGNORECASE):
        return text
    return None


def breadcrumb_fields(root: Tag, base: str) -> dict:
    trail = root.select_one('[aria-label*="breadcrumb" i], .breadcrumb, [itemtype$="/BreadcrumbList"]')
    # Category destinations in the observed navigation end with -for-sale.
    breadcrumbs = [(link["href"], clean(link.get_text(" ", strip=True), 250))
                   for link in trail.select("a[href]", limit=30)] if trail else []
    if not breadcrumbs:
        for script in root.select('script[type="application/ld+json"]', limit=20):
            try:
                data = json.loads(script.get_text())
            except (ValueError, RecursionError):
                continue
            for node in json_objects(data):
                items = node.get("itemListElement")
                if node.get("@type") != "BreadcrumbList" or not isinstance(items, list):
                    continue
                for item in items[:30]:
                    if isinstance(item, dict):
                        ref = item.get("item")
                        href = scalar(ref.get("@id") or ref.get("url")) if isinstance(ref, dict) else scalar(ref)
                        name = scalar(item.get("name")) or (scalar(ref.get("name")) if isinstance(ref, dict) else None)
                        breadcrumbs.append((href, name))
                break
            if breadcrumbs:
                break
    categories = dict.fromkeys(name for ref, name in breadcrumbs if name and ref and (url := link_url(base, ref))
                               and urlsplit(url).hostname == urlsplit(base).hostname
                               and urlsplit(url).path.rstrip("/").endswith("-for-sale"))
    return dict(zip(("category", "subcategory"), categories))


def mudah_details(page: Page) -> dict:
    root = page.soup.select_one("main, [role=main]") or page.soup
    fields = breadcrumb_fields(page.soup, page.url) | labeled_fields(root)
    heading = root.select_one("h1")
    if heading:
        for node in heading.find_all_next(["p", "span", "div", "time"], limit=80):
            if root not in node.parents:
                break
            text = clean(node.get_text(" ", strip=True), 200)
            if text and (match := re.search(r"\bList-ID\s*:\s*(\d{5,})\b", text, re.IGNORECASE)):
                fields.update(name=clean(heading.get_text(" ", strip=True)), source_id=match[1])
                if (stamp := POSTING_STAMP.search(text)) and "published_at" not in fields:
                    fields["published_at"] = stamp[0]
                if value := element_value(node.select_one("time[datetime]"), "datetime"):
                    fields["published_at"] = value
                break
    published = root.select_one('time[datetime][itemprop~="datePublished"], time[datetime][itemprop~="datePosted"], '
                                'time[datetime][data-testid="ad-published-at"]')
    if value := (element_value(published, "datetime") or meta(page.soup, "article:published_time")):
        fields["published_at"] = value
    if description := (description_text(root) or embedded_description(page) or metadata_description(page, heading)):
        fields["description"] = description
    photos = {}
    for image in root.select("img", limit=300):
        alt = image.get("alt", "")
        in_gallery = image.find_parent(attrs={"aria-roledescription": "carousel"})
        if in_gallery or (isinstance(alt, str) and PHOTO_LABEL.search(alt)):
            for url in preferred_image(image):
                photos[url] = None
    if photos:
        fields["image"] = list(photos)
    return fields

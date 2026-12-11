import argparse
import datetime
import json
import os
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlparse
from urllib.request import Request, urlopen


KML_NS = "http://www.opengis.net/kml/2.2"
GX_NS = "http://www.google.com/kml/ext/2.2"

ET.register_namespace("", KML_NS)
ET.register_namespace("gx", GX_NS)


def qn(ns: str, tag: str) -> str:
    return f"{{{ns}}}{tag}"


def add_sub(parent: ET.Element, tag: str, text: str | None = None, ns: str = KML_NS) -> ET.Element:
    el = ET.SubElement(parent, qn(ns, tag))
    if text is not None:
        el.text = text
    return el


def add_style(doc: ET.Element, style_id: str, color_abgr: str, scale: float = 1.0) -> None:
    style = add_sub(doc, "Style")
    style.set("id", style_id)

    icon_style = add_sub(style, "IconStyle")
    add_sub(icon_style, "color", color_abgr)
    add_sub(icon_style, "scale", str(scale))
    icon = add_sub(icon_style, "Icon")
    add_sub(icon, "href", "http://maps.google.com/mapfiles/kml/shapes/placemark_circle.png")

    poly_style = add_sub(style, "PolyStyle")
    add_sub(poly_style, "color", color_abgr)
    add_sub(poly_style, "fill", "1")
    add_sub(poly_style, "outline", "1")


def add_point_placemark(
    folder: ET.Element,
    name: str,
    description: str,
    lon: float,
    lat: float,
    style_url: str,
) -> None:
    pm = add_sub(folder, "Placemark")
    add_sub(pm, "name", name)
    add_sub(pm, "description", description)
    add_sub(pm, "styleUrl", style_url)
    point = add_sub(pm, "Point")
    add_sub(point, "coordinates", f"{lon},{lat},0")


def add_polygon_placemark(
    folder: ET.Element,
    name: str,
    description: str,
    coords_lon_lat: list[list[float] | tuple[float, float]],
    style_url: str,
) -> None:
    clean_coords = [
        (float(c[0]), float(c[1]))
        for c in coords_lon_lat
        if isinstance(c, (list, tuple)) and len(c) >= 2
    ]
    if len(clean_coords) < 3:
        return
    if clean_coords[0] != clean_coords[-1]:
        clean_coords.append(clean_coords[0])

    pm = add_sub(folder, "Placemark")
    add_sub(pm, "name", name)
    add_sub(pm, "description", description)
    add_sub(pm, "styleUrl", style_url)
    poly = add_sub(pm, "Polygon")
    outer = add_sub(poly, "outerBoundaryIs")
    ring = add_sub(outer, "LinearRing")
    coord_str = " ".join(f"{lon},{lat},0" for lon, lat in clean_coords)
    add_sub(ring, "coordinates", coord_str)


def is_valid_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def fetch_text(url: str) -> str:
    if not is_valid_http_url(url):
        raise ValueError(f"Invalid or disallowed URL: {url}")
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 (AIP-KML-Updater/1.0)"})
    with urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


def extract_basic_entries_from_html(html: str, category: str) -> list[dict]:
    clean_text = re.sub(r"<[^>]+>", " ", html)
    clean_text = re.sub(r"\s+", " ", clean_text).strip()

    pattern = re.compile(
        r"\b(?:AIP\s+)?(?:SUP|AMDT|Amendment|Supplement)\s*[-–/:]?\s*[A-Z0-9/.-]+",
        re.IGNORECASE,
    )
    entries = []
    seen = set()
    for match in pattern.finditer(clean_text):
        ref = match.group(0).strip()
        key = ref.lower()
        if key in seen:
            continue
        seen.add(key)
        start = max(0, match.start() - 60)
        end = min(len(clean_text), match.end() + 140)
        snippet = clean_text[start:end].strip()
        entries.append({
            "title": f"[{category}] {ref}",
            "description": snippet,
        })
        if len(entries) >= 100:
            break
    return entries


def populate_section(
    folder: ET.Element,
    items: list,
    category_label: str,
    style_url: str,
    now_utc: str,
) -> None:
    for item in items:
        if isinstance(item, str) and item.startswith("http"):
            try:
                html = fetch_text(item)
                entries = extract_basic_entries_from_html(html, category_label)
                if not entries:
                    add_point_placemark(
                        folder,
                        f"{category_label} - No Automatic Matches",
                        f"Page fetched with no references matched by the base pattern.\nSource: {item}\nUpdated: {now_utc}",
                        -9.1393,
                        38.7223,
                        style_url,
                    )
                for entry in entries:
                    add_point_placemark(
                        folder,
                        entry["title"],
                        f"{entry['description']}\nSource: {item}\nUpdated: {now_utc}",
                        -9.1393,
                        38.7223,
                        style_url,
                    )
            except Exception as exc:
                add_point_placemark(
                    folder,
                    f"{category_label} - Read Warning",
                    f"Unable to fetch source ({item}): {exc}\nUpdated: {now_utc}",
                    -9.1393,
                    38.7223,
                    style_url,
                )
        elif isinstance(item, dict):
            name = str(item.get("name", f"{category_label} Item"))
            desc = f"{item.get('description', '')}\nUpdated: {now_utc}".strip()
            if item.get("polygon"):
                add_polygon_placemark(folder, name, desc, item["polygon"], style_url)
            elif item.get("lon") is not None and item.get("lat") is not None:
                add_point_placemark(
                    folder,
                    name,
                    desc,
                    float(item["lon"]),
                    float(item["lat"]),
                    style_url,
                )


def build_kml(sources_path: str, output_path: str) -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    config = {"aip_items": [], "amendments": [], "supplements": []}
    if os.path.exists(sources_path):
        with open(sources_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict):
                config.update(loaded)

    kml = ET.Element("kml")
    kml.set("xmlns", KML_NS)
    kml.set("xmlns:gx", GX_NS)

    doc = add_sub(kml, "Document")
    add_sub(doc, "name", "Portugal AIP + Amendments & Supplements")
    add_sub(
        doc,
        "description",
        f"Automatically generated on: {now_utc} (daily schedule at 04:00 UTC).",
    )

    add_style(doc, "#style_aip", "ff00aa00", 1.0)
    add_style(doc, "#style_amdt", "ff0088ff", 1.1)
    add_style(doc, "#style_sup", "780000ff", 1.1)

    folder_aip = add_sub(doc, "Folder")
    add_sub(folder_aip, "name", "AIP Base")

    folder_amdt = add_sub(doc, "Folder")
    add_sub(folder_amdt, "name", "AIP Amendments")

    folder_sup = add_sub(doc, "Folder")
    add_sub(folder_sup, "name", "AIP Supplements")

    populate_section(folder_aip, config.get("aip_items", []), "AIP", "#style_aip", now_utc)
    populate_section(folder_amdt, config.get("amendments", []), "AMDT", "#style_amdt", now_utc)
    populate_section(folder_sup, config.get("supplements", []), "SUP", "#style_sup", now_utc)

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    tree = ET.ElementTree(kml)
    ET.indent(tree, space="  ")
    tree.write(output_path, encoding="utf-8", xml_declaration=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate KML file for AIP, Amendments, and Supplements.")
    parser.add_argument("--sources", default="data/sources.json", help="Path to sources JSON file.")
    parser.add_argument("--output", default="docs/aip_completo.kml", help="Path to output KML file.")
    args = parser.parse_args()
    build_kml(args.sources, args.output)


if __name__ == "__main__":
    main()

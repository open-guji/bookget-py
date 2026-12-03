"""HathiTrust adapter: id extraction and Bibliographic API parsing (offline)."""

import asyncio

import pytest

from bookget.adapters import AdapterRegistry
from bookget.adapters.other.hathitrust import HathiTrustAdapter
from bookget.exceptions import DownloadError, MetadataExtractionError

MARC = """<?xml version="1.0" encoding="UTF-8"?>
<collection xmlns="http://www.loc.gov/MARC21/slim"><record>
<controlfield tag="008">930101s1893    ch            000 0 chi d</controlfield>
<datafield tag="100" ind1="1" ind2=" "><subfield code="6">880-01</subfield>
  <subfield code="a">Wang, Tao,</subfield><subfield code="d">1828-1897.</subfield></datafield>
<datafield tag="245" ind1="1" ind2="0"><subfield code="6">880-02</subfield>
  <subfield code="a">Song bin suo hua /</subfield></datafield>
<datafield tag="260" ind1=" " ind2=" "><subfield code="a">[Shanghai] :</subfield>
  <subfield code="b">Song yin lu,</subfield></datafield>
<datafield tag="880" ind1="1" ind2=" "><subfield code="6">100-01/$1</subfield>
  <subfield code="a">王韜,</subfield></datafield>
<datafield tag="880" ind1="1" ind2="0"><subfield code="6">245-02/$1</subfield>
  <subfield code="a">淞濱瑣話 /</subfield></datafield>
</record></collection>"""

SAMPLE = {
    "records": {
        "001234567": {
            "recordURL": "https://catalog.hathitrust.org/Record/001234567",
            "titles": ["Song bin suo hua /"],
            "publishDates": ["1893"],
            "marc-xml": MARC,
        }
    },
    "items": [
        {"orig": "University of California", "fromRecord": "001234567",
         "htid": "uc1.a0010354801", "rightsCode": "pd",
         "usRightsString": "Full view", "enumcron": "v.1-4"},
        {"orig": "University of California", "fromRecord": "001234567",
         "htid": "uc1.a0010354802", "rightsCode": "pdus",
         "usRightsString": "Full view", "enumcron": "v.5-8"},
    ],
}


@pytest.fixture
def adapter():
    return HathiTrustAdapter()


@pytest.mark.parametrize("url,expected", [
    ("https://babel.hathitrust.org/cgi/pt?id=uc1.a0010354801&seq=7", "uc1.a0010354801"),
    ("https://babel.hathitrust.org/cgi/pt?seq=3;id=mdp.39015066980734", "mdp.39015066980734"),
    ("https://hdl.handle.net/2027/uc1.a0010354801", "uc1.a0010354801"),
    ("https://catalog.hathitrust.org/Record/001234567", "record:001234567"),
    ("uc1.a0010354801", "uc1.a0010354801"),
])
def test_extract_book_id(adapter, url, expected):
    assert adapter.extract_book_id(url) == expected


def test_extract_book_id_invalid(adapter):
    with pytest.raises(MetadataExtractionError):
        adapter.extract_book_id("https://www.hathitrust.org/about")


def test_registry_routes_urls():
    for url in ("https://babel.hathitrust.org/cgi/pt?id=uc1.x",
                "https://hdl.handle.net/2027/uc1.x",
                "https://catalog.hathitrust.org/Record/1"):
        assert AdapterRegistry.get_for_url(url) is HathiTrustAdapter


def test_api_url(adapter):
    assert adapter._api_url("uc1.a").endswith("/api/volumes/full/htid/uc1.a.json")
    assert adapter._api_url("record:42").endswith("/api/volumes/full/recordnumber/42.json")


def test_parse_volume_json():
    meta = HathiTrustAdapter.parse_volume_json("uc1.a0010354801", SAMPLE)
    assert meta.title == "淞濱瑣話"
    assert "Song bin suo hua" in meta.alt_titles
    assert meta.creators[0].name == "王韜"
    assert meta.date_normalized == "1893"
    assert meta.publisher == "Song yin lu"
    assert meta.language == "chi"
    assert meta.license == "pd"
    assert meta.volume_info == "v.1-4"
    assert meta.volumes == 2
    assert meta.source_url == "https://babel.hathitrust.org/cgi/pt?id=uc1.a0010354801"


def test_parse_picks_requested_item():
    meta = HathiTrustAdapter.parse_volume_json("uc1.a0010354802", SAMPLE)
    assert meta.license == "pdus"
    assert meta.volume_info == "v.5-8"


def test_parse_bad_marc_is_tolerated():
    data = {**SAMPLE, "records": {"001234567": {**SAMPLE["records"]["001234567"],
                                               "marc-xml": "<not xml"}}}
    meta = HathiTrustAdapter.parse_volume_json("uc1.a0010354801", data)
    assert meta.title == "Song bin suo hua"


def test_images_refused_with_guidance(adapter):
    with pytest.raises(DownloadError, match="HathiTrust"):
        asyncio.run(adapter.get_image_list("uc1.a0010354801"))


def test_parse_real_api_response():
    """Real catalog API response captured 2026-12-03 (松濱瑣話, pd)."""
    import json
    import pathlib
    path = pathlib.Path(__file__).parent / "fixtures" / "hathitrust" / "uc1.a0010354801.json"
    meta = HathiTrustAdapter.parse_volume_json(
        "uc1.a0010354801", json.loads(path.read_text(encoding="utf-8")))
    assert meta.title.startswith("淞濱瑣话")
    assert meta.creators[0].name == "王韬"
    assert meta.publisher == "淞隠廬"
    assert meta.date_normalized == "1893"
    assert meta.language == "chi"
    assert meta.rights.startswith("pd:")
    assert meta.volume_info == "v.1-4"

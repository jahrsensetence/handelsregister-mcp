"""Offline tests for the register announcements (Registerbekanntmachungen) search.

The fixtures in tests/fixtures/ keep the markup structure of the portal's pages but
contain only invented companies, places and register numbers. No test touches the network.
"""

from datetime import date
from pathlib import Path
from urllib.parse import parse_qsl

import mechanize
import pytest

from handelsregister_mcp import server
from handelsregister_mcp.client import HandelsregisterClient, RegisterError
from handelsregister_mcp.parsers import (
    _announcement_category,
    _portal_date_to_iso,
    parse_announcement_detail,
    parse_announcement_list,
)
from handelsregister_mcp.ratelimit import RateLimiter

FIXTURES = Path(__file__).parent / "fixtures"
FORM_HTML = (FIXTURES / "announcement_form.html").read_text(encoding="utf-8")
DETAIL_HTML = (FIXTURES / "announcement_detail.html").read_text(encoding="utf-8")
FORM_URL = "https://www.handelsregister.de/rp_web/bekanntmachungen/welcome.xhtml"
ERROR_MESSAGE = (
    '<div class="ui-message ui-message-error"><span class="ui-message-error-detail">'
    "The entry you made is not valid. - Please correct.</span></div>"
)


def _response(html: str, url: str = FORM_URL, content_type: str = "text/html;charset=UTF-8"):
    return mechanize.make_response(
        html.encode("utf-8"), [("Content-Type", content_type)], url, 200, "OK"
    )


@pytest.fixture
def client(tmp_path):
    return HandelsregisterClient(download_dir=tmp_path)


# --------------------------------------------------------------------- parsers


def test_portal_date_to_iso():
    assert _portal_date_to_iso("28/11/2026") == "2026-11-28"  # English portal
    assert _portal_date_to_iso("28.11.2026") == "2026-11-28"  # German portal
    assert _portal_date_to_iso("28/11/2026 (Announcement date)") == "2026-11-28"
    assert _portal_date_to_iso("") is None


def test_announcement_category_labels():
    assert _announcement_category("Cancellation announcement") == "deletion_notice"
    assert _announcement_category(
        "Cancellation announcement under the Transformation Act") == "transformation"
    assert _announcement_category("Submission of new documents") == "new_documents"
    assert _announcement_category("Other register publications") == "other"
    assert _announcement_category(
        "Special register announcements WITHOUT relation to the electronic register"
    ) == "special_register"
    assert _announcement_category("Löschungsankündigung") == "deletion_notice"
    assert _announcement_category("Sonstige Registerbekanntmachung") == "other"
    assert _announcement_category("something new") is None
    assert _announcement_category(None) is None


def test_parse_announcement_list():
    rows, refs = parse_announcement_list(FORM_HTML)
    assert [r["index"] for r in rows] == [0, 1, 2, 3, 4]  # empty days yield no rows
    assert rows[0] == {
        "index": 0, "date": "2026-11-28", "court": "Augsburg", "register_number": "HRB 99001",
        "company": "Muster Beispiel GmbH", "seat": "Musterstadt",
        "category": "transformation",
        "title": "Cancellation announcement under the Transformation Act",
    }
    assert refs[0] == {"datum": "Sat Nov 28 00:00:00 CET 2026", "id": "900001"}
    assert refs[3]["id"] == "900004"


def test_parse_announcement_list_edge_cases():
    rows, _ = parse_announcement_list(FORM_HTML)
    # register-number suffix is kept, the company name's "&" is decoded, the seat is split
    # off at the last " – "
    assert rows[1]["register_number"] == "HRA 99002 B"
    assert rows[1]["court"] == "Memmingen"
    assert rows[1]["company"] == "Probe & Co. KG"
    assert rows[1]["seat"] == "Beispielhausen (Allgäu)"
    # "Formerly district court ..." after the register number is not part of the court
    assert rows[2]["court"] == "Musterburg"
    assert rows[2]["register_number"] == "VR 99003"
    assert rows[2]["category"] == "deletion_notice"
    # leading "– Bekanntmachung gelöscht –" line; company line without a seat separator
    assert rows[3]["title"] == "Other register publications"
    assert rows[3]["company"] == "Probegenossenschaft eG Musterdorf"
    assert rows[3]["seat"] is None
    # special register announcements carry a file number instead of a register number
    assert rows[4]["category"] == "special_register"
    assert rows[4]["court"] == "Berlin (Musterbezirk)"
    assert rows[4]["register_number"] == "99 AR 1234/26 B (Altgericht: /HRA 99005 Nz"
    assert rows[4]["company"] == "Beispiel Holding AG"


def test_parse_announcement_list_no_hits_is_not_a_parse_error():
    # The portal renders one empty <dt>/<dd> pair per day: no hits, but a valid page.
    empty = ('<dl id="bekanntMachungenForm:datalistId_list">'
             '<dt class="ui-datalist-item"></dt><dd></dd></dl>')
    assert parse_announcement_list(empty) == ([], {})


def test_parse_announcement_list_unknown_markup_raises():
    with pytest.raises(ValueError, match="results list not found"):
        parse_announcement_list("<html><body><p>Wartungsarbeiten</p></body></html>")
    broken = FORM_HTML.replace("fireBekanntmachung0('Sat Nov 28 00:00:00 CET 2026', '900001')", "")
    with pytest.raises(ValueError, match="without portal reference"):
        parse_announcement_list(broken)


def test_parse_announcement_detail():
    detail = parse_announcement_detail(DETAIL_HTML)
    assert detail["entry_date"] == "2026-11-27"
    assert detail["company"] == "Muster Beispiel GmbH"
    assert detail["legal_form"] == "Limited liability company"
    assert detail["seat"] == "Musterstadt"
    assert detail["text"].startswith("Den Gläubigern der an der Verschmelzung")
    assert detail["text"].endswith("Beispieltext für den Test.")


def test_parse_announcement_detail_unknown_markup_raises():
    with pytest.raises(ValueError, match="panel not found"):
        parse_announcement_detail("<html><body>nothing</body></html>")
    no_entry_date = DETAIL_HTML.replace("27/11/2026", "kein Datum")
    with pytest.raises(ValueError, match="unexpected layout"):
        parse_announcement_detail(no_entry_date)


# ---------------------------------------------------------------------- client


def _form_pairs(client: HandelsregisterClient) -> dict[str, str]:
    return dict(client.browser.form.click_pairs())


def test_fill_announcement_form(client):
    client.browser.set_response(_response(FORM_HTML))
    client._fill_announcement_form(
        date(2026, 11, 4), date(2026, 12, 2), "BY", "Kempten (Allgäu)", "Kempten", "transformation"
    )
    pairs = _form_pairs(client)
    # the fixture's placeholder is dd/MM/yyyy (English portal)
    assert pairs["bekanntMachungenForm:datum_von_input"] == "04/11/2026"
    assert pairs["bekanntMachungenForm:datum_bis_input"] == "02/12/2026"
    assert pairs["bekanntMachungenForm:land_input"] == "BY"
    assert pairs["bekanntMachungenForm:registergericht_input"] == "Kempten (Allgäu)"
    assert pairs["bekanntMachungenForm:sitz"] == "Kempten"
    assert pairs["bekanntMachungenForm:kategorie_input"] == "2"


def test_fill_announcement_form_follows_the_portal_date_format(client):
    german = FORM_HTML.replace("dd/MM/yyyy", "dd.MM.yyyy")
    client.browser.set_response(_response(german))
    client._fill_announcement_form(date(2026, 11, 4), date(2026, 12, 2), None, None, None, None)
    pairs = _form_pairs(client)
    assert pairs["bekanntMachungenForm:datum_von_input"] == "04.11.2026"
    assert pairs["bekanntMachungenForm:land_input"] == ""  # unset filters stay "all"
    assert pairs["bekanntMachungenForm:kategorie_input"] == ""


@pytest.mark.parametrize("field, value", [("state", "XX"), ("court", "Atlantis")])
def test_fill_announcement_form_rejects_values_the_portal_does_not_offer(client, field, value):
    client.browser.set_response(_response(FORM_HTML))
    args = {"state": None, "court": None, "seat": None, "category": None, field: value}
    with pytest.raises(ValueError, match=f"{field} '{value}' is not offered"):
        client._fill_announcement_form(date(2026, 11, 4), date(2026, 12, 2), **args)


def test_search_announcements_rejects_unknown_category(client):
    with pytest.raises(ValueError, match="category must be one of"):
        client.search_announcements(date(2026, 11, 4), date(2026, 12, 2), category="nope")


def test_parse_announcements_keeps_session_references(client):
    rows = client._parse_announcements(FORM_HTML)
    assert len(rows) == 5
    assert client._announcement_refs[1]["id"] == "900002"
    assert client._announcement_source == "bekanntMachungenForm:j_idt173"
    assert client.messages == []


def test_parse_announcements_portal_rejection_returns_messages_not_a_stale_list(client):
    # On invalid input the portal shows its error next to the previous list.
    rejected = FORM_HTML.replace("<dl ", ERROR_MESSAGE + "<dl ", 1)
    assert client._parse_announcements(rejected) == []
    assert client.messages == ["The entry you made is not valid. - Please correct."]
    assert client._announcement_refs == {}


def test_parse_announcements_unknown_markup_is_an_error_not_an_empty_list(client):
    with pytest.raises(RegisterError, match="markup may have changed"):
        client._parse_announcements("<html><body>Maintenance</body></html>")


def test_fetch_announcement_replays_the_portal_ajax_call(client, monkeypatch):
    client._parse_announcements(FORM_HTML)
    client.browser.set_response(_response(FORM_HTML))
    requests = []
    replies = [
        _response('<partial-response><redirect url="/rp_web/einzelBekanntmachung/welcome.xhtml">'
                  "</redirect></partial-response>", content_type="text/xml;charset=UTF-8"),
        _response(DETAIL_HTML, url="https://www.handelsregister.de/rp_web/einzelBekanntmachung/"
                  "welcome.xhtml"),
    ]

    def fake_open(request, *args, **kwargs):
        requests.append(request)
        return replies.pop(0)

    monkeypatch.setattr(client.browser, "open", fake_open)
    result = client.fetch_announcement(1)

    post = requests[0]
    assert post.get_full_url() == FORM_URL
    assert post.get_header("Faces-request") == "partial/ajax"
    sent = dict(parse_qsl(post.data.decode("utf-8")))
    assert sent["javax.faces.source"] == "bekanntMachungenForm:j_idt173"
    assert sent["bekanntMachungenForm:j_idt173"] == "bekanntMachungenForm:j_idt173"
    assert sent["datum"] == "Sat Nov 28 00:00:00 CET 2026"
    assert sent["id"] == "900002"
    assert sent["javax.faces.ViewState"] == "-1000000000000000001:2000000000000000002"
    assert not [k for k in sent if k.endswith(("rrbSuche", "rrbloeschen"))]  # no buttons
    assert requests[1] == "https://www.handelsregister.de/rp_web/einzelBekanntmachung/welcome.xhtml"
    assert result["text"].startswith("Den Gläubigern")
    assert result["entry_date"] == "2026-11-27"
    assert result["content_type"] == "text/html;charset=UTF-8"


def test_fetch_announcement_unexpected_replies_are_errors(client, monkeypatch):
    client._parse_announcements(FORM_HTML)
    client.browser.set_response(_response(FORM_HTML))
    reply = _response("<partial-response></partial-response>", content_type="text/xml")
    monkeypatch.setattr(client.browser, "open", lambda *a, **k: reply)
    with pytest.raises(RegisterError, match="did not redirect"):
        client.fetch_announcement(0)

    offsite = _response('<partial-response><redirect url="https://example.org/x"/>'
                        "</partial-response>", content_type="text/xml")
    monkeypatch.setattr(client.browser, "open", lambda *a, **k: offsite)
    with pytest.raises(RegisterError, match="Unexpected redirect target"):
        client.fetch_announcement(0)


def test_fetch_announcement_needs_a_search_first(client):
    with pytest.raises(RegisterError, match="No announcement 0"):
        client.fetch_announcement(0)
    client._parse_announcements(FORM_HTML)
    with pytest.raises(RegisterError, match="No announcement 9"):
        client.fetch_announcement(9)


# ---------------------------------------------------------------------- server


def test_announcement_query_normalises_the_input():
    query = server._announcement_query(
        "2026-11-04", "2026-12-02", " by ", " Augsburg ", "", "transformation")
    assert query == {"date_from": "2026-11-04", "date_to": "2026-12-02", "state": "BY",
                     "court": "Augsburg", "seat": None, "category": "transformation"}


@pytest.mark.parametrize("date_from, date_to, message", [
    ("04.11.2026", "2026-12-02", "ISO dates"),
    ("2026-11-04", "2026-13-02", "ISO dates"),
    ("20261104", "2026-12-02", "ISO dates"),
    ("2026-12-03", "2026-12-02", "must not be after"),
    ("2026-01-01", "2026-12-02", "must not exceed 62 days"),
])
def test_announcement_query_rejects_bad_dates(date_from, date_to, message):
    with pytest.raises(ValueError, match=message):
        server._announcement_query(date_from, date_to, None, None, None, None)


def test_announcement_query_accepts_the_maximum_span_and_rejects_bad_categories():
    assert server._announcement_query("2026-10-01", "2026-12-02", None, None, None, None)
    with pytest.raises(ValueError, match="category must be one of"):
        server._announcement_query("2026-11-04", "2026-12-02", None, None, None, "nope")


class _FakeClient:
    """Stands in for HandelsregisterClient so the tools run without a portal."""

    def __init__(self, rows, messages=()):
        self.rows, self.messages, self.calls = rows, list(messages), []

    def search_announcements(self, date_from, date_to, **filters):
        self.calls.append((date_from, date_to, filters))
        return self.rows

    def fetch_announcement(self, index):
        return {"entry_date": "2026-11-27", "company": "x", "legal_form": "GmbH", "seat": "y",
                "text": f"text {index}", "content_type": "text/html;charset=UTF-8"}


def _rows(n):
    return [{"index": i, "date": "2026-11-28", "court": "Augsburg", "register_number": "HRB 1",
             "company": f"Firma {i}", "seat": "Ort", "category": "transformation",
             "title": "t"} for i in range(n)]


@pytest.fixture
def tools(tmp_path, monkeypatch):
    limiter = RateLimiter(max_per_hour=10, state_path=tmp_path / "rl.json")
    fake = _FakeClient(_rows(3))
    monkeypatch.setattr(server, "_limiter", limiter)
    monkeypatch.setattr(server, "_new_client", lambda: fake)
    return fake, limiter


def test_search_announcements_tool(tools):
    fake, limiter = tools
    result = server.search_announcements("2026-11-04", "2026-12-02", state="by",
                                         court="Augsburg", category="transformation",
                                         max_results=2)
    assert result["count"] == 3
    assert result["truncated"] is True
    assert [a["index"] for a in result["announcements"]] == [0, 1]
    assert result["messages"] == []
    assert result["query"]["state"] == "BY"
    assert fake.calls == [(date(2026, 11, 4), date(2026, 12, 2),
                           {"state": "BY", "court": "Augsburg", "seat": None,
                            "category": "transformation"})]
    assert limiter.status()["used_last_hour"] == 1


def test_search_announcements_tool_returns_portal_messages(tools):
    fake, _ = tools
    fake.rows, fake.messages = [], ["The entry you made is not valid. - Please correct."]
    result = server.search_announcements("2026-11-04", "2026-12-02")
    assert result["count"] == 0
    assert result["messages"] == fake.messages


def test_search_announcements_tool_validates_before_touching_the_portal(tools):
    fake, limiter = tools
    assert "ISO dates" in server.search_announcements("yesterday", "2026-12-02")["error"]
    assert "max_results" in server.search_announcements(
        "2026-11-04", "2026-12-02", max_results=0)["error"]
    assert fake.calls == []
    assert limiter.status()["used_last_hour"] == 0


def test_search_announcements_tool_reports_rate_limit(tools):
    _, limiter = tools
    limiter.max_per_hour = 1
    limiter.check_and_consume()
    result = server.search_announcements("2026-11-04", "2026-12-02")
    assert "Rate limit reached" in result["error"]
    assert result["retry_after_seconds"] > 0


def test_fetch_announcement_tool(tools):
    _, limiter = tools
    result = server.fetch_announcement("2026-11-04", "2026-12-02", 1, court="Augsburg")
    assert result["index"] == 1
    assert result["company"] == "Firma 1"
    assert result["text"] == "text 1"
    assert result["content_type"] == "text/html;charset=UTF-8"
    assert limiter.status()["used_last_hour"] == 2  # search session + opening the text


def test_fetch_announcement_tool_index_out_of_range_costs_one_slot(tools):
    _, limiter = tools
    result = server.fetch_announcement("2026-11-04", "2026-12-02", 3)
    assert "out of range" in result["error"]
    assert limiter.status()["used_last_hour"] == 1

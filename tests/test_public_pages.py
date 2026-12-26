"""Public pages render, and the home page links to the case study."""

import pytest


@pytest.mark.parametrize("path, heading", [
    ("/", "I answer business questions with data"),
    ("/projects", "Which cities are missing their trip targets?"),
    ("/about", "What I work with"),
    ("/blog", 'href="/projects/portfolio"'),
    ("/projects/portfolio", "What it records about you"),
    ("/contact", "Email is best"),
    ("/projects/insightagent", "What it would take inside a company"),
    ("/experience/vyapar", "Which upgrades came from sales calls?"),
])
def test_page_renders(client, path, heading):
    resp = client.get(path)
    assert resp.status_code == 200
    assert heading in resp.text


def test_home_links_to_case_study(client):
    assert 'href="/projects/insightagent"' in client.get("/").text

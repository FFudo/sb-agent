from sbagent import markdown as md


def test_split_and_parse_frontmatter():
    text = "---\ntags: uol, compsci\ncourse: CM2040\n---\n# Title\nbody\n"
    fm, body = md.split_frontmatter(text)
    assert fm == "tags: uol, compsci\ncourse: CM2040\n"
    assert body == "# Title\nbody\n"
    assert md.parse_frontmatter(text)["course"] == "CM2040"
    assert md.split_frontmatter("no fm\n") == (None, "no fm\n")
    assert md.split_frontmatter("---\n---\nx") == ("", "x")


def test_set_and_remove_frontmatter_value_keeps_other_lines():
    text = "---\ntags: uol, compsci\naliases:\n  - a\n  - b\n---\nbody\n"
    t2 = md.set_frontmatter_value(text, "agent", "fixing")
    assert t2 == "---\ntags: uol, compsci\naliases:\n  - a\n  - b\nagent: fixing\n---\nbody\n"
    t3 = md.set_frontmatter_value(t2, "agent", None)
    assert t3 == text
    assert md.set_frontmatter_value("body\n", "source", "import") == (
        "---\nsource: import\n---\nbody\n"
    )
    # Removing the last key drops the empty block.
    assert md.set_frontmatter_value("---\nagent: fix\n---\nbody\n", "agent", None) == "body\n"
    # Replacing a block value.
    assert md.set_frontmatter_value(text, "aliases", "x").startswith(
        "---\ntags: uol, compsci\naliases: x\n---"
    )


def test_tags_comma_string_style_is_preserved():
    text = "---\ntags: uol, compsci\n---\nx\n"
    assert md.frontmatter_tags(text) == ["uol", "compsci"]
    assert md.add_tags(text, ["databases", "uol"]) == "---\ntags: uol, compsci, databases\n---\nx\n"


def test_tags_other_styles():
    assert md.add_tags("---\ntags: [a, b]\n---\n", ["c"]) == "---\ntags: [a, b, c]\n---\n"
    assert md.add_tags("---\ntags:\n  - a\n---\n", ["c"]) == "---\ntags:\n  - a\n  - c\n---\n"
    assert md.add_tags("---\ntags: a\n---\n", ["c"]) == "---\ntags: a, c\n---\n"
    assert md.add_tags('---\ntags: "a b"\n---\n', ["c"]) == '---\ntags: "a b c"\n---\n'
    assert md.add_tags("plain\n", ["Neu Tag"]) == "---\ntags: neu-tag\n---\nplain\n"
    assert md.add_tags("---\ntags: a\n---\n", ["#A"]) == "---\ntags: a\n---\n"


def test_body_tags_ignore_headings_code_and_urls():
    text = "# Heading\nText #garden and #mushroom-growing.\n```\n#notatag\n```\nhttps://x.y/#frag\n"
    assert md.all_tags(text) == ["garden", "mushroom-growing"]


def test_segments_roundtrip_and_kinds():
    body = "intro\n\n```lua\nx = 1\n```\n| a | b |\n|---|---|\n| 1 | 2 |\nend\n"
    segs = md.segments(body)
    assert "".join(s for _, s in segs) == body
    assert [k for k, _ in segs] == ["text", "code", "table", "text"]


def test_wiki_links_and_title():
    text = "---\ntitle: Real Title\n---\nSee [[TCP-IP]] and [[Folder/Page|alias]] and [[x#Head]].\n"
    assert md.wiki_links(text) == ["TCP-IP", "Folder/Page", "x"]
    assert md.title_of(text, "fallback") == "Real Title"
    assert md.title_of("# Heading One\n", "f") == "Heading One"
    assert md.title_of("nothing", "f") == "f"


def test_link_mentions_first_plain_occurrence_only():
    text = (
        "---\ntitle: packet switching\n---\n"
        "# Packet Switching\n"
        "`Packet Switching` in code. Packet switching is how TCP-IP works.\n"
        "Again packet switching.\n"
    )
    res = md.link_mentions(text, ["Packet Switching", "TCP-IP", "Missing"])
    assert res.linked == ["Packet Switching", "TCP-IP"]
    assert "# Packet Switching\n" in res.text  # heading untouched
    assert "title: packet switching" in res.text  # frontmatter untouched
    assert "[[Packet Switching|Packet switching]] is how [[TCP-IP]] works." in res.text
    assert "Again packet switching." in res.text


def test_link_mentions_skips_existing_links_and_urls():
    text = "Read [[Milo]] and https://milo.example/Milo ok\n"
    assert md.link_mentions(text, ["Milo"]).linked == []
    res = md.link_mentions("about Folder pages: Garden plan\n", ["Projects/Garden plan"])
    assert res.text == "about Folder pages: [[Projects/Garden plan|Garden plan]]\n"


def test_similarity_and_protected_tokens():
    a = "Das ist ein Test mit [[Link]] und #tag sowie https://a.b/c"
    assert md.similarity(a, a) == 1.0
    assert md.similarity(a, a.replace("Test", "Tset")) > 0.9
    assert md.similarity(a, "völlig anderer Text") < 0.5
    toks = md.protected_tokens(a + " `code` ${1+1}")
    assert {"[[Link]]", "#tag", "https://a.b/c", "`code`", "${1+1}"} <= toks


def test_append_related_once():
    t = md.append_related("text\n", ["A", "B"])
    assert t == "text\n\n## Related\n- [[A]]\n- [[B]]\n"
    assert md.append_related(t, ["C"]) == t

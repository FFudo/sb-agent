import json

import pytest

from sbagent.ops import enrich, fixer, importer, mapping, setup
from sbagent.writer import WriteRefusedError
from tests.fakes.fake_space import FakeTasks, make_agent

PAGES = {
    "index": "# Home\nWelcome.\n",
    "TCP-IP": "---\ntags: uol, compsci\n---\n# TCP-IP\nThe internet protocol suite and packet switching.\n",
    "Packet Switching": "---\ntags: uol\n---\nData is split into packets.\n",
    "Garten/Tomaten": "Tomaten brauchen Sonne. #garden\n",
    "Library/Std": "lib\n",
}


async def test_writer_rules_backup_log(tmp_path):
    agent, space, _ = make_agent(
        tmp_path, dict(PAGES), SILVERBULLET__WRITE_PREFIXES="[Test/, Agent/]"
    )
    w = agent.writer
    with pytest.raises(WriteRefusedError, match="write_prefixes"):
        await w.replace("index", "x", "y", action="t", detail="d")
    space.pages["Test/A"] = "old\n"
    space.versions["Test/A"] = 1
    b = await w.replace("Test/A", "old\n", "new\n", action="fix", detail="d")
    assert space.pages["Test/A"] == "new\n"
    assert b is not None and b.read() == "old\n"
    assert w.backups.get("Test/A").id == b.id
    line = json.loads((tmp_path / "changes.jsonl").read_text().splitlines()[0])
    assert line["page"] == "Test/A" and line["backup"] == b.id
    await w.flush_log()
    log_pages = [p for p in space.pages if p.startswith("Agent/Log/")]
    assert len(log_pages) == 1
    assert "**fix** [[Test/A]]" in space.pages[log_pages[0]]
    # Second flush appends.
    await w.replace("Test/A", "new\n", "newer\n", action="fix", detail="again")
    await w.flush_log()
    assert space.pages[log_pages[0]].count("**fix**") == 2


async def test_writer_protected_and_dry_run(tmp_path):
    agent, space, printed = make_agent(tmp_path, dict(PAGES), DRY_RUN="true")
    with pytest.raises(WriteRefusedError, match="protected"):
        agent.writer.check("Library/Std")
    agent.writer.check("Library/Agent/Commands", agent_owned=True)
    await agent.writer.replace("index", PAGES["index"], "changed\n", action="fix", detail="d")
    assert space.pages["index"] == PAGES["index"]
    assert "+changed" in printed[0]
    assert not (tmp_path / "backups").exists()


async def test_sync_incremental_and_summaries(tmp_path):
    tasks = FakeTasks(summarize=lambda p, c: f"Summary of {p}")
    agent, space, _ = make_agent(tmp_path, dict(PAGES), tasks)
    space.pages["Long"] = "word " * 40
    space.versions["Long"] = 1
    stats = await mapping.sync(agent, summaries=True)
    assert stats.pages == 6 and stats.changed == 6
    assert agent.db.get("TCP-IP").tags == ["uol", "compsci"]
    assert agent.db.get("Long").summary == "Summary of Long"
    assert tasks.calls.count("summarize") == 1  # short pages get no LLM summary

    stats = await mapping.sync(agent, summaries=True)
    assert stats.changed == 0 and tasks.calls.count("summarize") == 1

    space.pages["Long"] = "other " * 40
    space.touch("Long")
    del space.pages["index"]
    stats = await mapping.sync(agent, summaries=True)
    assert (stats.changed, stats.removed) == (1, 1)
    assert tasks.calls.count("summarize") == 2
    report = mapping.report(agent)
    assert "Notes: 4 (1 protected" in report and "uol (2)" in report


async def test_publish_map_page(tmp_path):
    agent, space, _ = make_agent(tmp_path, dict(PAGES), MAP__PUBLISH_PAGE="true")
    await mapping.sync(agent, summaries=False)
    text = space.pages["Agent/Map"]
    assert "- [[TCP-IP]]" in text and "## Garten/" in text
    n = len(space.calls)
    await mapping.publish(agent)  # unchanged: no write
    assert len(space.calls) == n


def test_choose_tags_limits_new_and_uses_synonyms(tmp_path):
    agent, _, _ = make_agent(tmp_path, TAGS__SYNONYMS="[[recipe, recipes, rezepte]]")
    cfg = agent.cfg
    vocab = {"uol", "recipe"}
    assert enrich.choose_tags(
        cfg, ["Rezepte", "brandnew", "another-new", "uol"], ["uol"], vocab
    ) == [
        "recipe",
        "brandnew",
    ]


async def test_tag_vocabulary_ignores_protected_pages(tmp_path):
    seen = {}

    def tags(content, current, vocabulary, rules):
        seen.update(vocabulary)
        return ["meta/skill", "uol"]

    pages = {**PAGES, "Library/Skill": "---\ntags: meta/skill\n---\nx\n"}
    agent, _, _ = make_agent(tmp_path, pages, FakeTasks(tags=tags), TAGS__MAX_NEW_PER_NOTE="0")
    await mapping.sync(agent, summaries=False)
    _text, added = await enrich.add_tags(agent, "Some note.\n")
    assert "meta/skill" not in seen and seen["uol"] == 2
    assert added == ["uol"]  # meta/skill counts as new, and no new tags are allowed


async def test_links_use_llm_choice_and_mentions(tmp_path):
    tasks = FakeTasks(links=lambda page, c, cands, r: [n for n, _ in cands if n == "TCP-IP"])
    agent, _, _ = make_agent(tmp_path, dict(PAGES), tasks)
    await mapping.sync(agent, summaries=False)
    out = await enrich.add_links(
        agent, "New", "We use tcp-ip and packet switching.\n", related_section=False
    )
    assert out.linked == ["TCP-IP"]
    assert "[[TCP-IP|tcp-ip]]" in out.text
    assert "[[Packet Switching" not in out.text


async def test_import_places_tags_links_and_marks(tmp_path):
    tasks = FakeTasks(
        place=lambda t, c, folders, r: ("Garten/", "Gurken"),
        tags=lambda *a: ["garden", "vegetables", "extra-new"],
        links=lambda page, c, cands, r: ["Garten/Tomaten"],
    )
    agent, space, _ = make_agent(tmp_path, dict(PAGES), tasks)
    await mapping.sync(agent, summaries=False)
    res = await importer.import_note(agent, "gurken.md", "Gurken neben Tomaten pflanzen.\r\n")
    assert res.ok, res.message
    assert res.page == "Garten/Gurken"
    text = space.pages["Garten/Gurken"]
    assert text.startswith("---\nsource: import\ntags: garden, vegetables\n---\n")
    assert "[[Garten/Tomaten|Tomaten]]" in text
    assert "\r" not in text
    # Same title again: never overwrite, number it.
    res2 = await importer.import_note(agent, "gurken.md", "Noch mehr Gurken.\n")
    assert res2.page == "Garten/Gurken (2)"


async def test_import_under_write_prefix_in_test_mode(tmp_path):
    agent, _space, _ = make_agent(
        tmp_path, dict(PAGES), FakeTasks(), SILVERBULLET__WRITE_PREFIXES="[Test/]"
    )
    res = await importer.import_note(agent, "note.md", "# My Note\ntext\n", folder="Garten/")
    assert res.page == "Test/Garten/My Note"
    res = await importer.import_note(agent, "x.md", "   \n")
    assert not res.ok and res.message == "empty file"


async def test_inbox_waits_until_settled_then_moves(tmp_path):
    tasks = FakeTasks(place=lambda t, c, f, r: ("Garten/", t))
    agent, space, _ = make_agent(tmp_path, dict(PAGES), tasks)
    space.pages["Inbox/Beeren"] = "Himbeeren schneiden.\n"
    space.touch("Inbox/Beeren")
    infos = await space.list_pages()
    assert await importer.process_inbox(agent, infos) == []  # first sighting
    results = await importer.process_inbox(agent, await space.list_pages())
    assert [r.page for r in results] == ["Garten/Beeren"]
    assert "Inbox/Beeren" not in space.pages
    assert agent.writer.backups.get("Inbox/Beeren").read() == "Himbeeren schneiden.\n"


async def test_fix_flag_flow(tmp_path):
    original = (
        "---\ntags: uol\nagent: fix\n---\n"
        "Dis is a sentense with [[TCP-IP]].\n\n"
        "```python\nprint('dis')\n```\n"
        "Second paragraf here.\n"
    )
    fixes = {
        "Dis is a sentense with [[TCP-IP]].": "This is a sentence with [[TCP-IP]].",
        "Second paragraf here.": "Second paragraph here.",
    }
    tasks = FakeTasks(fix=lambda c: fixes.get(c, c))
    agent, space, _ = make_agent(tmp_path, {**PAGES, "Note": original}, tasks)
    infos = await space.list_pages()
    flagged = [i.name for i in infos if i.flag == "fix"]
    assert flagged == ["Note"]
    results = await fixer.process_flagged(agent, flagged)
    assert results[0].changed == 2
    text = space.pages["Note"]
    assert text == (
        "---\ntags: uol\n---\n"
        "This is a sentence with [[TCP-IP]].\n\n"
        "```python\nprint('dis')\n```\n"
        "Second paragraph here.\n"
    )
    assert tasks.calls.count("fix") == 2  # code block never sent
    assert agent.writer.backups.list("Note")[-1].read() == original


async def test_fix_rejects_lossy_changes(tmp_path):
    original = "Keep [[TCP-IP]] and #tag in this sentence please.\n"
    tasks = FakeTasks(fix=lambda c: "Keep TCP-IP and tag in this sentence please.")
    agent, space, _ = make_agent(tmp_path, {"Note": original}, tasks)
    res = await fixer.fix_page(agent, "Note", explicit=True)
    assert (res.changed, res.rejected, res.written) == (0, 1, False)
    assert space.pages["Note"] == original


async def test_fix_refuses_protected_and_off(tmp_path):
    agent, _, _ = make_agent(tmp_path, {**PAGES, "Off": "---\nagent: off\n---\nx\n"}, FakeTasks())
    with pytest.raises(fixer.FixRefusedError):
        await fixer.fix_page(agent, "Library/Std", explicit=True)
    with pytest.raises(fixer.FixRefusedError):
        await fixer.fix_page(agent, "Off")


async def test_fix_failure_clears_flag(tmp_path):
    def boom(c):
        raise ValueError("model broke")

    agent, space, _ = make_agent(
        tmp_path, {"N": "---\nagent: fix\n---\nSome text here.\n"}, FakeTasks(fix=boom)
    )
    assert await fixer.process_flagged(agent, ["N"]) == []
    assert space.pages["N"] == "Some text here.\n"


async def test_install_pages_and_restore(tmp_path):
    agent, space, _ = make_agent(tmp_path, dict(PAGES))
    done = await setup.install_pages(agent)
    assert done == ["Agent/Rules", "Library/Agent/Commands"]
    cmds = space.pages["Library/Agent/Commands"]
    assert "```space-lua" in cmds and "{{" not in cmds and 'local key = "agent"' in cmds
    assert await setup.install_pages(agent) == []
    space.pages["Agent/Rules"] = "my rules\n"
    assert await setup.install_pages(agent, force=True) == []  # commands unchanged, rules kept
    assert space.pages["Agent/Rules"] == "my rules\n"

    await agent.writer.replace("index", PAGES["index"], "broken\n", action="fix", detail="d")
    backup = agent.writer.backups.get("index")
    assert await setup.restore(agent, "index", backup) == f"restored backup {backup.id}"
    assert space.pages["index"] == PAGES["index"]
    assert agent.writer.backups.get("index").read() == "broken\n"  # restore is undoable

from catlog.config import load_rules_dict
from catlog.rules import Rules, tokens

R = Rules.from_dict(load_rules_dict())


def test_tokens_split_camel_case_and_separators():
    assert tokens("WeddingEdit_v3") == ["wedding", "edit", "v3"]


def test_classify():
    assert R.classify("final_v3.mp4") == ("A", "mp4")
    assert R.classify("results.CSV") == ("B", "csv")
    assert R.classify("Project.prproj")[0] == "E"
    assert R.classify("x.weird")[0] == "U"
    for junk in (".DS_Store", "~$doc.docx", "Thumbs.db", ".gitignore", "a.tmp", "notes~"):
        assert R.classify(junk)[0] == "F", junk


def test_claims_output_and_version_words():
    c = R.claims("Render/final_v3.mp4")
    assert "final" in c.positive and "render" in c.positive and "v3" in c.version
    assert c.resource_dir is None and c.junk_dir is None


def test_claims_resource_and_junk_folders():
    assert R.claims("Footage/clip001.mov").resource_dir == "Footage"
    assert R.claims("Adobe Premiere Pro Auto-Save/p.prproj").junk_dir == "Adobe Premiere Pro Auto-Save"
    assert R.claims("node_modules/x.js").junk_dir == "node_modules"
    assert R.claims(".hidden/x.txt").junk_dir == ".hidden"


def test_claims_negative_words_and_digit_suffix():
    assert "copy" in R.claims("Copy of design.psd").negative
    assert R.claims("results2.csv").positive      # trailing digits are ignored


def test_buckets():
    def b(rel):
        name = rel.split("/")[-1]
        klass, ext = R.classify(name)
        return R.bucket(R.claims(rel), klass, ext, name)

    assert b("Render/final.mp4") == "outputs"
    assert b("Footage/clip.mov") == "resources"
    assert b("Project.prproj") == "resources"
    assert b("README.md") == "docs"
    assert b("a.tmp") == "ignored"
    assert b("cache/model.pt") == "ignored"
    assert b("mystery.xyz") == "resources"


def test_keyword_value():
    assert R.keyword_value(R.claims("Render/final_v3.mp4"))[0] == 0.95
    assert R.keyword_value(R.claims("Footage/final.mov"))[0] == 0.0       # resource folder wins
    assert R.keyword_value(R.claims("Copy of design.png"))[0] == 0.0      # 0.2 - 0.3, clamped
    assert R.keyword_value(R.claims("plain.mp4"))[0] == 0.2


def test_markers():
    assert R.is_marker_file("Project.PRPROJ") and R.is_marker_file("package.json")
    assert not R.is_marker_file("notes.txt")
    assert R.is_marker_dir(".git")

"""Fixed Turkish retrieval examples for strict context and explicit search."""
import tempfile
import unittest
from pathlib import Path

from vesper.core import MemoryStore
from vesper.sync import SyncEngine


NOTES = {
    "atlas": "# Atlas\nAtlas projesi için kalıcı depolama tercihi SQLite. İlk sürümde yazma işlemleri tek kuyrukta tutulacak.",
    "orion": "# Orion\nOrion projesinde kalıcı depolama için PostgreSQL seçildi. Veri aktarımı hafta sonu yapılacak.",
    "saat": "# Çalışma saatleri\nÇarşamba sabahları araştırma için ayrıldı. Toplantı saatleri cuma öğleden sonra.",
    "ayar": "# Dağıtım\nKurulum dosyası `config.toml` olarak adlandırılacak. Lisans kararı MIT.",
    "ekip": "# Ekip etkinliği\nİzmir buluşması için davetler Aslı tarafından gönderilecek. Mekan seçimi katılımcılara bırakıldı.",
}
QUERIES = {
    "Atlas depolama": "atlas",
    "Orion veritabanı": "orion",
    "Çarşamba sabahları": "saat",
    "carsamba sabahlari": "saat",
    "config.toml": "ayar",
    "İzmir buluşması": "ekip",
    "Atlas için hangi veritabanını kullanacağız?": "atlas",
    "Aslı ne yapacaktı?": "ekip",
}


STRICT_QUERIES = {
    "Atlas depolama": "atlas",
    "Çarşamba sabahları": "saat",
    "carsamba sabahlari": "saat",
    "config.toml": "ayar",
    "İzmir buluşması": "ekip",
}


class NamedRetrievalTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.vault, self.state = root / "vault", root / "state"
        self.vault.mkdir()
        for name, body in NOTES.items():
            self.note(name, body)
        self.engine = SyncEngine(self.vault, self.state)
        self.engine.sync()
        self.store = MemoryStore(self.state, self.vault)

    def note(self, name, body):
        (self.vault / (name + ".md")).write_text(body + "\n", encoding="utf-8")

    def strict(self, query, project=None):
        return self.store.context_for("codex", query, strict=True, project=project)["records"]

    def test_first_source(self):
        for query, expected in QUERIES.items():
            with self.subTest(mode="retrieve", query=query):
                hits = self.store.retrieve(query)["records"]
                self.assertEqual([r["source"] for r in hits[:1]], [expected + ".md"])
        for query, expected in STRICT_QUERIES.items():
            with self.subTest(mode="strict", query=query):
                hits = self.strict(query)
                self.assertEqual([r["source"] for r in hits[:1]], [expected + ".md"])

    def test_abstains(self):
        for query in ("kahve kavurma makinesi", "tamam", "Zeynep ne yapacaktı?",
                      "Atlas için hangi kahveyi seçeceğiz?", "Atlas lisansı",
                      "Merkür veritabanı", "Orion veritabanını sil", "Atlas ve Orion veritabanı"):
            with self.subTest(query=query):
                self.assertEqual(self.strict(query), [])

    def test_ambiguous_and_scoped(self):
        self.note("diger", "# Sunum\nAtlas sunumunu Aslı hazırlayacak.")
        self.note("orion", "---\nvisibility: private\n---\n" + NOTES["orion"])
        self.engine.sync()
        for q in ("Atlas veritabanı", "Aslı ne yapacaktı?", "Orion veritabanı"):
            self.assertEqual(self.strict(q), [])
        self.assertEqual(self.strict("Atlas veritabanı", project="other"), [])

import json
import tempfile
import unittest
from pathlib import Path

from knowledge.prd_reader import FeishuPrdReader


class FakeCli:
    def __init__(self):
        self.fetches = []
        self.searches = []
        self.nodes = {
            "": [
                {"title": "业务产品部", "node_token": "business", "has_child": True, "obj_type": "docx"}
            ],
            "business": [
                {"title": "产品文档", "node_token": "products", "has_child": True, "obj_type": "docx"}
            ],
            "products": [
                {"title": "400_高思运营", "node_token": "ops", "has_child": True, "obj_type": "docx"}
            ],
            "ops": [
                {"title": "450_PRD", "node_token": "prd", "has_child": True, "obj_type": "docx"}
            ],
            "prd": [
                {
                    "title": "324_家长端",
                    "node_token": "parent",
                    "has_child": True,
                    "obj_type": "docx",
                }
            ],
            "parent": [
                {
                    "title": "【PRD】-课程详情页购课交互优化",
                    "node_token": "doc-1",
                    "obj_token": "obj-1",
                    "has_child": False,
                    "obj_type": "docx",
                },
                {
                    "title": "说明文档",
                    "node_token": "doc-2",
                    "obj_token": "obj-2",
                    "has_child": False,
                    "obj_type": "docx",
                },
            ],
        }

    def list_spaces(self):
        return [{"name": "产研知识库", "space_id": "space-1"}]

    def list_wiki_nodes(self, *, space_id, parent_node_token, page_size):
        return self.nodes[parent_node_token]

    def search_wiki_documents(self, *, space_id, query, page_size, max_pages):
        self.searches.append(query)
        return [{
            "result_meta": {
                "token": "search-doc",
                "url": "https://aixuexi.feishu.cn/wiki/search-doc",
                "update_time_iso": "2026-12-24T00:00:00Z",
                "doc_types": "DOCX",
            },
            "title_highlighted": "【PRD】-家长端课程购买",
        }]

    def get_wiki_node(self, node_token):
        return {"obj_token": f"obj-{node_token}", "updated_at": "2026-12-24T00:00:00Z"}

    def fetch_document(self, node_token, domain):
        self.fetches.append(node_token)
        return {"content": f"# {node_token}\n验收条件", "revision_id": 1}


class FeishuPrdReaderTests(unittest.TestCase):
    def test_resolves_omitted_intermediate_directory_and_reads_prd(self):
        with tempfile.TemporaryDirectory() as tmp:
            reader = FeishuPrdReader(FakeCli(), cache_dir=tmp)
            result = reader.read_folder(
                space="产研知识库",
                path="业务产品部/产品文档/400_高思运营/324_家长端",
                limit=0,
            )
            self.assertEqual(result.resolved_path[-2:], ["450_PRD", "324_家长端"])
            self.assertEqual(len(result.documents), 1)
            self.assertEqual(result.documents[0].title, "【PRD】-课程详情页购课交互优化")
            self.assertTrue(Path(result.documents[0].cache_file).exists())
            self.assertEqual(reader.cli.fetches, ["doc-1"])

    def test_uses_cache_on_second_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = FakeCli()
            reader = FeishuPrdReader(cli, cache_dir=tmp)
            reader.read_folder(space="产研知识库", path="业务产品部/产品文档/400_高思运营/324_家长端")
            reader.read_folder(space="产研知识库", path="业务产品部/产品文档/400_高思运营/324_家长端")
            self.assertEqual(cli.fetches, ["doc-1"])

    def test_broad_space_uses_search_instead_of_recursive_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = FakeCli()
            reader = FeishuPrdReader(cli, cache_dir=tmp)
            result = reader.read_folder(
                space="产研知识库", path="", keywords=["家长端"], limit=1
            )
            self.assertEqual(result.resolved_path, ["产研知识库"])
            self.assertEqual(len(result.documents), 1)
            self.assertEqual(cli.searches, ["家长端"])

    def test_refresh_ignores_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = FakeCli()
            reader = FeishuPrdReader(cli, cache_dir=tmp)
            reader.read_folder(space="产研知识库", path="业务产品部/产品文档/400_高思运营/324_家长端")
            reader.read_folder(
                space="产研知识库",
                path="业务产品部/产品文档/400_高思运营/324_家长端",
                refresh=True,
            )
            self.assertEqual(cli.fetches, ["doc-1", "doc-1"])


if __name__ == "__main__":
    unittest.main()

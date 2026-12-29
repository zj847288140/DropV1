"""针对内容提取性能与回填行为的回归测试。"""
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from app.config import workspace_key
from app.content_indexer import extract_text
from app.database import FileRecord, FileRepository


class FtsStartupTest(unittest.TestCase):
    def test_no_full_rebuild_on_every_start(self):
        """ initialize 第二次调用不应再次全表重建 FTS（重启秒开的关键）。 """
        tmp = Path(tempfile.mkdtemp(prefix='fts_test_'))
        db = tmp / 't.db'
        repo = FileRepository(db_file=db)
        repo.initialize()

        # 造一些文件并写入正文，确保 fts_version 已是 '1'
        rec = FileRecord(
            new_path=str(tmp / 'a.py'), filename='a.py', ext='.py',
            file_size=10, created_at='2026-01-01', workspace='ws',
        )
        repo.insert(rec)
        repo.update_content(1, 'hello world')
        repo.initialize()

        with repo._connection() as conn:
            version = conn.execute(
                "SELECT value FROM meta WHERE key='fts_version'"
            ).fetchone()
            fts_rows = conn.execute(
                "SELECT rowid FROM files_fts WHERE files_fts MATCH '\"hello\"'"
            ).fetchall()
        self.assertIsNotNone(version)
        self.assertEqual(version[0], '1')
        # 正文仍可被 FTS 命中，说明索引完好且没有在 initialize 时被清空
        self.assertTrue(fts_rows)



class ExtractPerfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='extract_test_'))

    def _binary_head(self) -> bytes:
        return (b'\x00\x01\x02\xff' * 25) * 1024  # 100KB 二进制

    def test_unknown_binary_is_fast(self):
        """未知/二进制文件提取必须毫秒级，不能触发昂贵的编码嗅探。"""
        path = self.tmp / 'blob'
        path.write_bytes(self._binary_head())
        started = time.perf_counter()
        for _ in range(20):
            extract_text(path)
        per_call = (time.perf_counter() - started) / 20
        self.assertLess(
            per_call, 0.02,
            f'未知格式单文件提取耗时 {per_call*1000:.1f}ms，预期 <20ms',
        )

    def test_shebang_noext_still_found(self):
        """无后缀脚本的 shebang 仍必须能被提取（用户核心诉求）。"""
        path = self.tmp / 'tool'
        path.write_text('#!/usr/bin/python3\nprint(1)\n', encoding='utf-8')
        self.assertIn('#!/usr/bin/python3', extract_text(path))

    def test_known_py_fast(self):
        path = self.tmp / 'a.py'
        path.write_text('#!/usr/bin/python3\nprint(1)\n', encoding='utf-8')
        started = time.perf_counter()
        for _ in range(100):
            extract_text(path)
        per_call = (time.perf_counter() - started) / 100
        self.assertLess(per_call, 0.02, f'.py 提取耗时 {per_call*1000:.2f}ms')


class FastPageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fastpage_test_'))
        self.repo = FileRepository(db_file=self.tmp / 't.db')
        self.repo.initialize()
        self.ws = workspace_key('ws')
        for i in range(60):
            rec = FileRecord(
                new_path=str(self.tmp / f'f{i}.txt'), filename=f'f{i}.txt',
                ext='.txt', file_size=10, created_at=f'2026-01-01T00:{i:02d}',
                workspace=self.ws,
            )
            self.repo.insert(rec)
            self.repo.update_content(rec.id, 'keyword_hit ' * 20 if i % 3 == 0 else 'other')

    def test_fast_page_skips_count_but_rows_match(self):
        """count=False 不扫全表统计总数，返回首页与完整查询一致。"""
        fast, total = self.repo.query_page(
            keyword='keyword_hit', limit=10, count=False, workspace=self.ws
        )
        self.assertEqual(total, -1)
        self.assertEqual(len(fast), 10)
        _, exact = self.repo.query_page(
            keyword='keyword_hit', limit=0, count=True, workspace=self.ws
        )
        full, exact2 = self.repo.query_page(
            keyword='keyword_hit', limit=10, count=True, workspace=self.ws
        )
        self.assertEqual(exact, exact2)
        self.assertEqual([r.id for r in fast], [r.id for r in full])

    def test_progress_check_cancels_stale_query(self):
        """关键词变化后可通过 progress_check 中止过期 SQL，连接仍可复用。"""
        with self.assertRaises(sqlite3.OperationalError):
            self.repo.query_page(
                keyword='keyword_hit', limit=10, count=True,
                workspace=self.ws, progress_check=lambda: True,
            )
        rows, total = self.repo.query_page(
            keyword='keyword_hit', limit=10, count=True, workspace=self.ws
        )
        self.assertTrue(rows)
        self.assertEqual(total, 20)


if __name__ == '__main__':
    unittest.main(verbosity=2)

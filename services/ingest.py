"""文档入库服务：加载 → 分块 → 向量化 → 写库（离线阶段，一次做好、反复查询）。

分块策略按文件类型区分：
- Markdown（有 ## 标题的结构化文档）→ 按标题切，每块一个主题，并把章节名写进 metadata
- 纯文本 → 按字符切（300/30），块小而聚焦

为什么这么做（实测教训）：
  chunk_size=500 对只有 963 字的《员工手册》太大，只切出 3 块，
  每块混了 4~5 个不相关章节 → 块向量被通用文本主导 → 检索时"公司简介"成了万金油，
  对任何问题都排第一，真正相关的块反而被挤出 top_k。
  改成按标题切后变成 8 块（每块一个主题），评估指标 Recall@4 从 10% 提升到 90%。
"""
from langchain_community.document_loaders import TextLoader
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)

import hashlib

from config import settings
from services.vector_store import get_vector_store


def ingest(doc_path: str) -> int:
    """把一个文档切块并写入向量库，返回写入的块数。"""
    docs = TextLoader(doc_path, encoding="utf-8").load()

    if doc_path.lower().endswith((".md", ".markdown")):
        # 结构化文档：按 Markdown 标题切 → 每块一个主题
        text = "\n\n".join(d.page_content for d in docs)
        splitter = MarkdownHeaderTextSplitter(
            headers_to_split_on=[("##", "section")],
            strip_headers=False,          # 标题保留在正文里，相当于天然的上下文增强
        )
        chunks = splitter.split_text(text)
    else:
        # 非结构化文本：按字符切
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=300,
            chunk_overlap=30,
            separators=["\n\n", "\n", "。", " ", ""],
        )
        chunks = splitter.split_documents(docs)

    # 统一 metadata：每块都要有 source 和 section（纯文本块的 section 用空串）。
    # 为什么必须补齐：Milvus 的集合 schema 由"第一条写入的 metadata"决定——
    # 如果第一个入库的纯文本没有 section，整张表就没有 section 字段，
    # 之后手册块的章节名会被静默丢弃（评估 evidence_hit 会全挂）。空串兜底让结果与入库顺序无关。
    for chunk in chunks:
        chunk.metadata.setdefault("section", "")
        chunk.metadata.setdefault("source", doc_path)

    # 幂等：用内容哈希当块 id。
    # 旧版不传 ids 时，langchain 每次为每块生成随机 UUID——重跑一次库就翻倍（README 有说明）。
    # 现在：同内容 → 同 md5 → 同 id → 覆盖写入，重跑多少次结果都不变。
    # 同一文档内内容完全相同的块只写一次（同 id 在 Milvus upsert 里要求唯一）。
    seen: set[str] = set()
    ids: list[str] = []
    unique_chunks = []
    for chunk in chunks:
        digest = hashlib.md5(chunk.page_content.encode("utf-8")).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        ids.append(digest)
        unique_chunks.append(chunk)
    if not unique_chunks:
        return 0

    vs = get_vector_store()
    if settings.vector_backend.lower() == "milvus":
        # Milvus 的 add_documents 内部是 insert（重复 id 会冲突），用官方 upsert 覆盖；
        # 但 upsert 要求集合已存在——首次入库先走 add_documents 建集合，之后才 upsert
        if vs.col is None:
            vs.add_documents(unique_chunks, ids=ids)
        else:
            vs.upsert(ids=ids, documents=unique_chunks)
    else:
        # Chroma 的 add_documents 内部就是 upsert：传 ids 即覆盖
        vs.add_documents(unique_chunks, ids=ids)
    return len(unique_chunks)


if __name__ == "__main__":
    from config import BASE_DIR

    doc_path = BASE_DIR / "data" / "sample" / "星辰科技员工手册.md"
    n = ingest(str(doc_path))
    print(f"入库完成，共 {n} 块")

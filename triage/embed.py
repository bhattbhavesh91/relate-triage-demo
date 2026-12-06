import os
from functools import lru_cache

@lru_cache(1)
def _model():
    from fastembed import TextEmbedding
    return TextEmbedding("BAAI/bge-small-en-v1.5",
                         cache_dir=os.environ.get("FASTEMBED_CACHE", ".cache/fastembed"))

def text_of(title, body):
    return f"{title}\n{(body or '')[:1500]}"

def embed(texts):
    return [[float(x) for x in v] for v in _model().embed(list(texts))]
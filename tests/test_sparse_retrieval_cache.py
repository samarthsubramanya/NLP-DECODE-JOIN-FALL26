import sys
from pathlib import Path

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'evals'))
from sparse_retrieval_cache import QueryEncoder


class Encoder:
    def __init__(self,value):
        self.value=value
        self.calls=0

    def encode(self,texts):
        self.calls+=1
        return np.array([[self.value,len(text)] for text in texts],dtype=np.float32)


def test_raw_single_query_embeddings_are_reused_without_normalization(tmp_path):
    model=Encoder(2)
    first=QueryEncoder(model,tmp_path,{'model':'fixed','revision':'one'})
    assert np.array_equal(first.encode(['hello']),np.array([[2,5]],dtype=np.float32))
    first.encode(['hello'])
    assert model.calls==1
    second_model=Encoder(999)
    second=QueryEncoder(second_model,tmp_path,{'model':'fixed','revision':'one'})
    assert np.array_equal(second.encode(['hello']),first.encode(['hello']))
    assert second_model.calls==0
    updated=QueryEncoder(second_model,tmp_path,{'model':'fixed','revision':'two'})
    assert np.array_equal(updated.encode(['hello']),np.array([[999,5]],dtype=np.float32))
    assert second_model.calls==1

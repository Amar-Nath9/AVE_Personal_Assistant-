import pytest
from ave_shared.knowledge import path_key, SparseWeights

@pytest.mark.parametrize("path", ["data/../secret", "data/nul.txt", "data/x:stream", "data//x"])
def test_bad_path(path):
    with pytest.raises(ValueError):
        path_key(path)

def test_sparse_order():
    with pytest.raises(ValueError):
        SparseWeights(indices=[2, 1], values=[1., 2.])

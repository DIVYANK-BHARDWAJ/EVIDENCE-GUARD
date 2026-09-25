import transformers


def test_transformers_major_below_5():
    """Regression: ISSUE-QA-001 — CLIP's get_text_features/get_image_features return
    a dict-like object in transformers 5.x (no .norm()), breaking search embedding.
    The code targets the 4.x tensor API; requirements pins <5.0.0.
    Found by /qa on 2026-07-14.
    """
    major = int(transformers.__version__.split(".")[0])
    assert major < 5, (
        f"transformers {transformers.__version__} breaks CLIP embedding; "
        "pin transformers<5.0.0 in requirements.txt"
    )

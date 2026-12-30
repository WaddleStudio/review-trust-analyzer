"""The model that ml/train.py or ml/train_pipeline.py saves must be the one the app scores with."""
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from sklearn.ensemble import RandomForestClassifier

from app.services import inference
from app.services.inference import ModelService
from ml.train import MODEL_PATH as TRAIN_OUTPUT
from ml.train_pipeline import FEATURE_COLS, serialize

CLEAN = {
    "text_length": 80,
    "avg_word_length": 5.0,
    "sentiment_score": 0.1,
    "has_promo_keywords": False,
    "user_review_count_last_30d": 1,
    "semantic_promo_score": 0.0,
}


@pytest.fixture(autouse=True)
def no_llm():
    with patch("app.services.inference.llm_judge_service.judge", return_value=None):
        yield


@pytest.fixture
def no_trained_model(monkeypatch, tmp_path):
    monkeypatch.setattr(inference, "TRAINED_MODEL_PATH", tmp_path / "missing.pkl")


def test_app_reads_the_file_train_py_writes():
    assert inference.BASELINE_MODEL_PATH.samefile(TRAIN_OUTPUT)


def test_baseline_scores_reviews_on_a_fresh_checkout(no_trained_model):
    service = ModelService()
    assert service.uses_baseline

    clean = service.predict(dict(CLEAN), text="Fine dining experience.")
    promo = service.predict({**CLEAN, "has_promo_keywords": True}, text="Free gift")

    # The rule score is 1.0 and 0.7 here, so different values prove that the model answered.
    assert clean[4] != clean[3]
    assert clean[4] > 0.8
    assert promo[4] < 0.2


def test_unsegmented_chinese_text_is_not_suspicious_for_its_length(no_trained_model):
    # Without spaces, a 300-character review has an average "word" length of 300.
    features = {**CLEAN, "text_length": 300, "avg_word_length": 300.0}

    trust, suspicious, *_ = ModelService().predict(features, text="湯頭濃郁" * 75)

    assert trust > 0.8
    assert not suspicious


def test_model_from_train_pipeline_is_preferred(monkeypatch, tmp_path):
    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.random((40, len(FEATURE_COLS))), columns=FEATURE_COLS)
    model = RandomForestClassifier(n_estimators=5, random_state=0).fit(X, [0, 1] * 20)
    path = tmp_path / "artifacts" / "v2_rf_model.pkl"
    serialize(model, str(path))
    monkeypatch.setattr(inference, "TRAINED_MODEL_PATH", path)

    service = ModelService()

    assert isinstance(service.model, RandomForestClassifier)
    assert not service.uses_baseline
    row = pd.DataFrame([{**CLEAN, "has_promo_keywords": 0, "same_ip_review_count_last_7d": 0,
                         "rating_deviation_from_avg": 0.0, "is_extreme_rater": 0}])[FEATURE_COLS]
    assert service.predict(dict(CLEAN), text="ok")[4] == model.predict_proba(row)[0][0]


def test_unreadable_model_falls_back_to_the_baseline(monkeypatch, tmp_path):
    broken = tmp_path / "v2_rf_model.pkl"
    broken.write_bytes(b"not a model")
    monkeypatch.setattr(inference, "TRAINED_MODEL_PATH", broken)

    assert ModelService().uses_baseline


def test_no_model_scores_with_rules_only(monkeypatch, tmp_path, no_trained_model):
    monkeypatch.setattr(inference, "BASELINE_MODEL_PATH", tmp_path / "missing.pkl")

    service = ModelService()

    assert service.model is None
    trust, _, _, rule_score, model_score, *_ = service.predict(dict(CLEAN), text="ok")
    assert trust == rule_score == model_score

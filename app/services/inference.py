from pathlib import Path

import joblib
import pandas as pd

from features.semantic_features import calculate_semantic_promo_score
from app.services.llm_judge import llm_judge_service

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# First match wins: the model trained on human labels (ml/train_pipeline.py),
# then the synthetic-data baseline that ships with the repo (ml/train.py).
TRAINED_MODEL_PATH = PROJECT_ROOT / "verification" / "model_artifacts" / "v2_rf_model.pkl"
BASELINE_MODEL_PATH = PROJECT_ROOT / "ml" / "model.pkl"

# Ranges ml/train.py generates for the baseline. The baseline is linear, so values far outside
# them dominate the score: unsegmented Chinese text counts as one very long "word".
BASELINE_RANGES = {"text_length": (10, 500), "avg_word_length": (3.0, 8.0)}

LLM_LOWER_THRESHOLD = 0.30
LLM_UPPER_THRESHOLD = 0.70


class ModelService:
    def __init__(self):
        self.load_model()

    def load_model(self):
        self.model = None
        self.uses_baseline = False
        for path in (TRAINED_MODEL_PATH, BASELINE_MODEL_PATH):
            if not path.exists():
                continue
            try:
                # joblib.load reads both joblib files (train_pipeline.py) and plain pickles (train.py).
                self.model = joblib.load(path)
            except Exception as e:
                print(f"Could not load model from {path}: {e}")
                continue
            self.uses_baseline = path == BASELINE_MODEL_PATH
            print(f"Model loaded from {path}")
            return
        print("No model found. Scoring with rules only. Run ml/train.py to create the baseline.")

    def _model_input(self, values: dict) -> pd.DataFrame:
        """Keep the columns the loaded model was trained on, in its order."""
        if self.uses_baseline:
            for name, (low, high) in BASELINE_RANGES.items():
                values[name] = min(max(values[name], low), high)
        columns = getattr(self.model, "feature_names_in_", list(values))
        return pd.DataFrame([values])[list(columns)]

    def predict(self, features: dict, text: str = "") -> tuple:
        """
        Returns:
            (trust_prob, is_suspicious, reasons, rule_score, model_score,
             llm_verdict, llm_reasoning)
        llm_verdict and llm_reasoning are None unless hybrid score is in 0.30–0.70.
        """
        # --- Rule-based score ---
        rule_score = 1.0
        reasons = []
        semantic_score = features.get("semantic_promo_score", calculate_semantic_promo_score(text))

        if features.get("has_promo_keywords", False):
            rule_score -= 0.3
            reasons.append("Contains promotional keywords.")
        if features.get("user_review_count_last_30d", 1) > 5:
            rule_score -= 0.2
            reasons.append("High volume of reviews from user recently.")
        if features.get("text_length", 0) < 20 and abs(features.get("sentiment_score", 0)) > 0.8:
            rule_score -= 0.2
            reasons.append("Short text with extreme sentiment.")
        if semantic_score > 0.6:
            rule_score -= 0.4
            reasons.append(f"Semantically similar to promotional content (Score: {semantic_score:.2f}).")

        rule_score = max(0.0, rule_score)

        # --- ML model score ---
        if not self.model:
            trust_prob = rule_score
            model_score = rule_score
        else:
            values = {
                "text_length": features.get("text_length", 0),
                "avg_word_length": features.get("avg_word_length", 0.0),
                "sentiment_score": features.get("sentiment_score", 0.0),
                "has_promo_keywords": int(features.get("has_promo_keywords", False)),
                "semantic_promo_score": semantic_score,
                "user_review_count_last_30d": features.get("user_review_count_last_30d", 1),
                "same_ip_review_count_last_7d": features.get("same_ip_review_count_last_7d", 0),
                "rating_deviation_from_avg": features.get("rating_deviation_from_avg", 0.0),
                "is_extreme_rater": int(features.get("is_extreme_rater", False)),
            }
            try:
                feature_vector = self._model_input(values)
                model_score = self.model.predict_proba(feature_vector)[0][0]
                ml_suspicious = bool(self.model.predict(feature_vector)[0])
            except Exception as e:
                print("Model prediction error:", e)
                model_score = rule_score
                ml_suspicious = rule_score < 0.5

            if ml_suspicious:
                reasons.append("ML model flagged as suspicious.")
            trust_prob = (rule_score + model_score) / 2.0

        is_suspicious = trust_prob < 0.5

        # --- LLM judge for borderline cases ---
        llm_verdict = None
        llm_reasoning = None

        if LLM_LOWER_THRESHOLD <= trust_prob <= LLM_UPPER_THRESHOLD:
            result = llm_judge_service.judge(text, trust_prob)
            if result:
                llm_verdict = result.get("verdict")
                llm_reasoning = result.get("reasoning")

        return trust_prob, is_suspicious, reasons, rule_score, model_score, llm_verdict, llm_reasoning


model_service = ModelService()

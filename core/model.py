from hmac import digest
from pathlib import Path
from hashlib import sha256

import joblib
import numpy as np
import pandas as pd


class ModelService:
    def __init__(self, model_path: Path) -> None:
        if not model_path.is_file():
            raise FileNotFoundError(
                f"Model tidak ditemukan: {model_path}"
            )

        self._model = joblib.load(model_path)
        
        digest = sha256(model_path.read_bytes()).hexdigest()
        self.model_id = f"svr_rbf_{digest[:8]}"

        self.features = tuple(self._model.feature_names_in_)

        if len(self.features) != 9:
            raise ValueError(
                f"Model membutuhkan 9 fitur, ditemukan {len(self.features)}"
            )

    def predict(self, values: list[float]) -> float:
        if len(values) != len(self.features):
            raise ValueError("Jumlah fitur tidak sesuai")

        if not np.all(np.isfinite(values)):
            raise ValueError("Fitur harus berupa angka berhingga")

        frame = pd.DataFrame(
            [values],
            columns=list(self.features),
        )

        return float(self._model.predict(frame)[0])
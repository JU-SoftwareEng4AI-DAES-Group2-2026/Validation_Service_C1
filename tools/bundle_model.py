"""Copy the champion model from MLflow into the package as C1's fallback (N4).

C1 loads the bundled copy when the registry cannot be reached at startup. Run
this after promoting a new champion, then commit the two files it writes:

    MLFLOW_TRACKING_URI=http://localhost:5000 uv run python tools/bundle_model.py
"""

import json
import shutil

import mlflow.pyfunc
from mlflow import MlflowClient

from validation_service_c1.model_registry import (
    BUNDLE_INFO,
    MODEL_ALIAS,
    MODEL_NAME,
)
from validation_service_c1.unusual_condition import MODEL_PATH


def main() -> None:
    version = MlflowClient().get_model_version_by_alias(MODEL_NAME, MODEL_ALIAS)
    model = mlflow.pyfunc.load_model(f"models:/{MODEL_NAME}/{version.version}")
    source = model.unwrap_python_model().model_path  # the downloaded joblib file

    MODEL_PATH.parent.mkdir(exist_ok=True)
    shutil.copyfile(source, MODEL_PATH)
    BUNDLE_INFO.write_text(
        json.dumps(
            {
                "name": MODEL_NAME,
                "version": int(version.version),
                "model_type": version.tags.get("model_type", "unknown"),
                "run_id": version.run_id,
            },
            indent=2,
        )
        + "\n"
    )
    print(f"Bundled {MODEL_NAME} version {version.version} into {MODEL_PATH.parent}")


if __name__ == "__main__":
    main()

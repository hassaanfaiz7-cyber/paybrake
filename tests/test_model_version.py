"""The shipped model must load without warnings: scikit-learn only warns (InconsistentVersionWarning) when the
installed version differs from the one that saved the vectorizer, and its results may then be wrong."""
import warnings

from paybrake.scanner.scan import ROOT
from paybrake.detector.model import Detector


def test_shipped_model_loads_without_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        detector = Detector(ROOT / "detector" / "model" / "v1")
        assert detector.score(["Welcome to our store."]).shape == (1,)

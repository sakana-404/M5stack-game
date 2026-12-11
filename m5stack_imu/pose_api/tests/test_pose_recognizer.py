import io
import unittest
from contextlib import redirect_stdout

from pose_api.recognizer import PoseRecognizer


class PoseRecognizerConsoleTests(unittest.TestCase):
    def test_reports_only_when_pose_changes(self) -> None:
        recognizer = PoseRecognizer(model_name="unused-in-this-test")
        output = io.StringIO()
        with redirect_stdout(output):
            recognizer._report_pose_change("hands_up", 0.91)
            recognizer._report_pose_change("hands_up", 0.88)
            recognizer._report_pose_change("arms_crossed", 0.83)

        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("hands_up", lines[0])
        self.assertIn("arms_crossed", lines[1])


if __name__ == "__main__":
    unittest.main()

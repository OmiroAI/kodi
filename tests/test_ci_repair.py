import unittest
from kodi.ci_repair import summarize


class PublishedBuildDiagnosticTests(unittest.TestCase):
    def test_android_error_names_file_without_echoing_source_or_absolute_path(self):
        log = '/workspace/private/app/RecordingShare.java:48: error: cannot find symbol\nprivate source line'
        self.assertEqual(summarize(log), 'Compiler error in RecordingShare.java at line 48')

    def test_gradle_test_and_infrastructure_failure(self):
        self.assertEqual(summarize('ExampleTest > export FAILED'), 'Failed test: ExampleTest.export')
        self.assertEqual(summarize('Could not resolve example:dependency: HTTP 429'), '')

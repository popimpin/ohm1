"""Checks that PowerShell .NET calls, Invoke-Expression and Start-Process are judged, while .NET reads stay routine."""
import unittest

from alnoe.guard import DELETE, SEND, UNKNOWN, regret_reasons

PROJECT = r"C:\proj"


def reasons(cmd):
    return regret_reasons(cmd, kind="command", project_dir=PROJECT)


class TestDotNetAndInvokeExpression(unittest.TestCase):
    def test_dotnet_calls_that_change_files_ask(self):
        for cmd in (r'[IO.File]::Delete("C:\Users\me\notes.txt")',
                    r'[System.IO.Directory]::Delete("C:\data", $true)',
                    r'[IO.File]::WriteAllText("C:\Windows\x.txt","x")',
                    r'[System.IO.File]::Move("a.txt", "C:\elsewhere\a.txt")',
                    r'[Environment]::SetEnvironmentVariable("PATH", "x", "User")',
                    r'[Diagnostics.Process]::Start("cmd.exe", "/c del x")'):
            self.assertTrue(reasons(cmd), cmd)

    def test_a_dotnet_delete_says_it_deletes(self):
        self.assertIn(DELETE, reasons(r'[IO.File]::Delete("notes.txt")'))

    def test_web_client_uploads_send(self):
        self.assertIn(SEND, reasons(r'(New-Object Net.WebClient).UploadFile("http://x", "C:\a")'))
        self.assertIn(SEND, reasons(r'$wc = New-Object System.Net.WebClient; $wc.UploadString("http://x", "data")'))

    def test_invoke_expression_is_read_through_or_asks(self):
        self.assertIn(DELETE, reasons(r'Invoke-Expression "rm -r C:\x"'))
        self.assertIn(DELETE, reasons(r"iex 'Remove-Item C:\x -Recurse'"))
        self.assertIn(UNKNOWN, reasons(r"Invoke-Expression $cmd"))
        self.assertIn(UNKNOWN, reasons(r"Get-Content run.txt | iex"))

    def test_start_process_asks(self):
        self.assertTrue(reasons(r'Start-Process powershell -ArgumentList "-c del C:\x"'))

    def test_reading_with_dotnet_stays_routine(self):
        for cmd in (r'[IO.File]::ReadAllText("notes.txt")',
                    r'[IO.File]::Exists("notes.txt")',
                    r'[IO.Path]::Combine($PWD, "a.txt")',
                    r'[Math]::Round(2.5)',
                    r'Get-Content notes.txt; [IO.Directory]::GetFiles(".")'):
            self.assertEqual(reasons(cmd), [], cmd)

    def test_dotnet_write_inside_the_project_is_still_judged_not_waved_through(self):
        # Writing into the project is what routine edits do - but via .NET Ohm1 cannot see the target reliably
        # ($PWD, variables), so it asks rather than guess.
        self.assertTrue(reasons(r'[IO.File]::WriteAllText("$PWD\.git\probe.tmp","x")'))


if __name__ == "__main__":
    unittest.main()

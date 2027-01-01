from dataclasses import dataclass


@dataclass(frozen=True)
class Task:
    id: str
    lang: str          # "csharp" or "python"
    target: str        # path of the file the model writes, relative to the fixture root
    spec: str          # what the model is asked to write (shown to the model)
    reference: str     # a known-good solution, used only to validate the hidden tests
    tests: str         # hidden tests, never shown to the model

from urllib.parse import quote


class RuleLine:
    def __init__(self, path, allowance):
        self.path = quote(path)
        self.allowance = allowance

    def applies_to(self, filename):
        if self.path == "*":
            return True
        return filename.startswith(self.path)

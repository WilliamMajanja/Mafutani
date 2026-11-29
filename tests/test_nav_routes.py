"""Navigation regression test.

Locks the rule that broke the Chart link twice: every nav link in
web/index.html must resolve to either an exact route in the SPA routes
map or a router prefix handler (e.g. /chart/<symbol>). An unmatched
link silently falls through to the dashboard -- this test makes that
impossible to ship.
"""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class NavRouteTests(unittest.TestCase):

    def _nav_hrefs(self):
        html = open(os.path.join(ROOT, "web", "index.html"),
                    encoding="utf-8").read()
        return re.findall(r'<a href="#(/[^"#]*)"', html)

    def _route_keys(self):
        src = open(os.path.join(ROOT, "web", "app.js"),
                   encoding="utf-8").read()
        m = re.search(r"var routes = \{(.*?)\};", src, re.S)
        self.assertIsNotNone(m, "routes map not found in web/app.js")
        return set(re.findall(r'"([^"]+)"\s*:', m.group(1)))

    def _router_prefixes(self):
        src = open(os.path.join(ROOT, "web", "app.js"),
                   encoding="utf-8").read()
        return set(re.findall(
            r'h\.indexOf\("(/[^"]+/)"\) === 0', src))

    def test_every_nav_link_resolves_to_a_route(self):
        keys = self._route_keys()
        prefixes = self._router_prefixes()
        for href in self._nav_hrefs():
            h = href.split("?")[0]
            if h in keys:
                continue
            if any(h.startswith(p) for p in prefixes):
                continue
            self.fail(
                "nav link #%s has no matching route (exact routes: %s; "
                "prefixes: %s) -- it would fall through to the "
                "dashboard" % (h, sorted(keys), sorted(prefixes)))

    def test_chart_nav_is_registered(self):
        keys = self._route_keys()
        self.assertIn("/chart", keys,
                      "bare /chart must be a route (nav links to it)")
        self.assertIn("/chart/", self._router_prefixes(),
                      "/chart/<symbol> deep links must stay handled")


if __name__ == "__main__":
    unittest.main(verbosity=2)

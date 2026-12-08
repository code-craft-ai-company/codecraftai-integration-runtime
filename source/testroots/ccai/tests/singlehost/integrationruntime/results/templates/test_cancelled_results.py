"""
    .. module:: ccai.tests.singlehost.integrationruntime.results.templates.test_cancelled_results
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: The HTML test summary shows CANCELLED results (D47 follow-up).

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>

    These tests load the shipped JavaScript files (not copies of them) into a Node.js ``vm`` context with a
    minimal DOM stand-in, and check that a CANCELLED test is counted and shown as cancelled, never as passed.
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []

import json
import os
import re
import shutil
import subprocess
import tempfile

import ccai.integrationruntime as integrationruntime_pkg
import ccai.testbase as testbase

from ccai.errors.exceptions import SkipError

STATIC_DIR = os.path.join(os.path.dirname(integrationruntime_pkg.__file__), "templates", "v2", "static")
JAVASCRIPT_DIR = os.path.join(STATIC_DIR, "javascript")
STYLES_DIR = os.path.join(STATIC_DIR, "styles")

# Loads the given files into one vm context, with stand-ins for the browser globals the class definitions
# touch, then runs the test body (which prints its JSON result).
NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const context = {
    console: console,
    HTMLElement: class {},
    customElements: { define: function () {} },
    document: { createElement: function () { return {}; } },
    window: {},
};
context.globalThis = context;
vm.createContext(context);
for (const path of %(files)s) {
    vm.runInContext(fs.readFileSync(path, "utf8"), context, { filename: path });
}
const body = %(body)s;
process.stdout.write(JSON.stringify(vm.runInContext("(" + body + ")()", context)));
"""


def _run_in_page_context(files, body):
    """
        Runs ``body`` (the source of a JavaScript function returning a JSON-able value) after loading ``files``.

        :returns: The parsed value.
    """
    if shutil.which("node") is None:
        raise SkipError("The HTML summary tests need Node.js ('node').")
    paths = [os.path.join(JAVASCRIPT_DIR, name) for name in files]
    script = NODE_HARNESS % {"files": json.dumps(paths), "body": json.dumps(body)}
    with tempfile.TemporaryDirectory() as tempdir:
        script_path = os.path.join(tempdir, "run.js")
        with open(script_path, "w", encoding="utf-8") as script_file:
            script_file.write(script)
        completed = subprocess.run(["node", script_path], capture_output=True, text=True, timeout=30)
    testbase.assert_equal(completed.returncode, 0, completed.stderr)
    rtnval = json.loads(completed.stdout)
    return rtnval


def _result_item(result, errors=(), failures=()):
    rtnval = {"name": "pkg.module#test_%s" % result.lower(), "monikers": [], "result": result,
              "detail": {"errors": list(errors), "failures": list(failures), "warnings": []}}
    return rtnval


def test_finalize_counts_a_cancelled_test_as_cancelled_not_passed():
    items = [_result_item("CANCELLED"), _result_item("PASSED"), _result_item("SKIPPED"),
             _result_item("CANCELLED", errors=[{"extype": "RuntimeError"}])]
    body = """function () {
        var counters = { passed: 0, errors: 0, failed: 0, cancelled: 0, skipped: 0 };
        var items = %s;
        var table = {};
        items.forEach(function (item) { finalize_test_result_item(item, counters, table); });
        return { counters: counters, details: items.map(function (item) { return item.detail; }) };
    }""" % json.dumps(items)
    result = _run_in_page_context(["testsummary.js"], body)
    testbase.assert_equal(result["counters"], {"passed": 1, "errors": 1, "failed": 0, "cancelled": 1, "skipped": 1})
    cancelled = result["details"][0]
    testbase.assert_true(cancelled["cancelled"])
    testbase.assert_false(cancelled["passed"])
    testbase.assert_false(cancelled["skipped"])
    # Errors still come first, as they do for every other result.
    testbase.assert_false(result["details"][3]["cancelled"])
    return


def test_finalize_counts_cancelled_with_counters_from_before_the_cancelled_field():
    body = """function () {
        var counters = { passed: 0, errors: 0, failed: 0, skipped: 0 };
        finalize_test_result_item(%s, counters, {});
        return counters;
    }""" % json.dumps(_result_item("CANCELLED"))
    result = _run_in_page_context(["testsummary.js"], body)
    testbase.assert_equal(result, {"passed": 0, "errors": 0, "failed": 0, "skipped": 0, "cancelled": 1})
    return


def test_status_helpers_tree_metrics_and_comparison_report_cancelled():
    detail = {"errors": [], "failures": [], "cancelled": True, "skipped": False, "passed": False}
    body = """function () {
        var test = { result: "CANCELLED", detail: %s };
        var node = { tests: [test, { result: "PASSED", detail: {} }],
                     children: { child: { tests: [test], children: {} } } };
        var detailProto = TestSummaryResultDetail.prototype;
        var metrics = detailProto._calculateNodeMetrics.call(detailProto, node);
        return {
            detail_status: detailProto._getTestStatus.call(detailProto, test),
            comparison_status: TestSummaryResultComparison.prototype._getTestStatus.call({}, test),
            trend_status: TestSummaryTrendAnalysis.prototype._getTestStatus.call({}, test),
            metrics: metrics,
            formatted: detailProto._formatMetrics.call(detailProto, metrics),
        };
    }""" % json.dumps(detail)
    result = _run_in_page_context([
        "webcomponent-helpers.js", "mojo-components.js", "testsummary-components.js", "testsummary-comparison.js",
    ], body)
    testbase.assert_equal(result["detail_status"], "CANCELLED")
    testbase.assert_equal(result["comparison_status"], "CANCELLED")
    testbase.assert_equal(result["trend_status"], "CANCELLED")
    testbase.assert_equal(result["metrics"], {"passed": 1, "failed": 0, "errored": 0, "cancelled": 2, "skipped": 0})
    testbase.assert_equal(result["formatted"],
                          '<span class="color-cancel">2C</span> <span class="color-pass">1P</span>')
    return


def test_every_result_row_and_grid_has_the_cancelled_column():
    """
        The rows share CSS grids: every row template with a skip column has a cancel column, and the grids have
        one more count column than before (E, F, C, S, P).
    """
    with open(os.path.join(JAVASCRIPT_DIR, "testsummary-components.js"), encoding="utf-8") as js_file:
        components = js_file.read()
    skip_rows = set(re.findall(r'<span id="id-(\w+)-skip"', components))
    cancel_rows = set(re.findall(r'<span id="id-(\w+)-cancel"', components))
    testbase.assert_equal(cancel_rows, skip_rows)
    testbase.assert_equal(len(skip_rows), 6)
    for marker in ('id="id-summary-metrics-cancel"', 'data-filter="CANCELLED"', '"ts-results-hdr-c"'):
        testbase.assert_true(marker in components, marker)

    with open(os.path.join(STYLES_DIR, "testsummary.css"), encoding="utf-8") as css_file:
        css = css_file.read()
    for grid, count_columns in ((".ts-results-hdr-grid", 5), (".ts-results-grp-grid", 5),
                                (".ts-results-items-grid", 5)):
        match = re.search(re.escape(grid) + r"\s*\{[^}]*grid-template-columns:\s*([^;]+);", css)
        testbase.assert_true(match is not None, grid)
        testbase.assert_equal(match.group(1).count("minmax(60px, max-content)"), count_columns, grid)
    with open(os.path.join(STYLES_DIR, "branding-theme.css"), encoding="utf-8") as css_file:
        theme = css_file.read()
    for marker in ("--color-cancel ", "--color-cancel-background", ".color-cancel"):
        testbase.assert_true(marker in theme, marker)
    return

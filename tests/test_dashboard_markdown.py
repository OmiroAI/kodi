import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which('node'), 'Node.js is required')
class DashboardMarkdownTests(unittest.TestCase):
    def test_description_markdown_and_untrusted_content(self):
        script = r'''
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const context = {};
context.window = context;
vm.createContext(context);
vm.runInContext(fs.readFileSync('kodi/dashboard_static/markdown-it.min.js', 'utf8'), context);
vm.runInContext(fs.readFileSync('kodi/dashboard_static/description.js', 'utf8'), context);
const render = context.renderDescription;
const html = render('- one\n- **two**\n\n[link](https://example.com) and *emphasis*');
assert.match(html, /<ul>/);
assert.match(html, /<li>one<\/li>/);
assert.match(html, /<strong>two<\/strong>/);
assert.match(html, /<em>emphasis<\/em>/);
assert.match(html, /href="https:\/\/example.com"/);
const hostile = render('<img src=x onerror=alert(1)>\n\n[bad](javascript:alert(1))\n\n![pixel](https://example.com/pixel)');
assert(!hostile.includes('<img'));
assert(!hostile.includes('href="javascript:'));
assert(hostile.includes('&lt;img'));
'''
        subprocess.run(['node', '-e', script], check=True, capture_output=True, text=True)

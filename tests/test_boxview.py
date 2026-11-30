"""Tests for the developer tools: tools/boxview.py and tools/box-update.sh.

boxview runs against a fake OpenWebif. box-update.sh runs under sh against a
fake GitHub, with fake opkg, init and ssh on PATH, so the update and deploy
paths are exercised end to end without a box.
"""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import boxview  # noqa: E402

SCRIPT = os.path.join(ROOT, "tools", "box-update.sh")
SHELL = shutil.which("dash") or shutil.which("sh")
SREF = "1:0:19:1B1D:802:2:11A0000:0:0:0:"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
REPO = "stumarti/MartinEnigma2"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def readText(path):
	with open(path) as f:
		return f.read()


def repoVersion():
	return readText(os.path.join(ROOT, "VERSION")).strip()


class FakeServer:
	"""HTTP server answering from a function: handle(path, query, headers) -> (code, body)."""

	def __init__(self, handle):
		self.requests = []
		fake = self

		class Handler(BaseHTTPRequestHandler):
			def do_GET(self):
				parsed = urllib.parse.urlparse(self.path)
				query = dict(urllib.parse.parse_qsl(parsed.query))
				fake.requests.append((parsed.path, query, self.headers.get("Authorization")))
				result = handle(parsed.path, query, self.headers)
				if callable(result):  # streaming response
					self.send_response(200)
					self.end_headers()
					try:
						result(self.wfile)
					except OSError:
						pass
					return
				code, body = result
				self.send_response(code)
				self.send_header("Content-Length", str(len(body)))
				self.end_headers()
				self.wfile.write(body)

			def log_message(self, *args):
				return

		self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
		self.port = self.server.server_address[1]
		self.url = "http://127.0.0.1:%d" % self.port
		threading.Thread(target=self.server.serve_forever, daemon=True).start()

	def stop(self):
		self.server.shutdown()
		self.server.server_close()

	def paths(self):
		return [path for path, _, _ in self.requests]


class FakeOpenWebif(FakeServer):

	def __init__(self, grabBytes=b"JPEGDATA", requireAuth=None):
		self.grabBytes = grabBytes

		def stream(out):
			for _ in range(100):
				out.write(b"\x47" * 1880)
				out.flush()
				time.sleep(0.02)

		def handle(path, query, headers):
			if requireAuth and headers.get("Authorization") != requireAuth:
				return 401, b"login"
			if path == "/grab":
				return 200, self.grabBytes
			if path == "/api/remotecontrol":
				return 200, b'{"result": true}'
			if path == "/api/statusinfo":
				return 200, json.dumps({"currservice_serviceref": SREF, "currservice_name": "RTE One", "inStandby": "false"}).encode()
			if path == "/api/about":
				return 200, b'{"info": {"imagedistro": "openatv"}}'
			if path == "/" + SREF:
				return stream
			return 404, b"nope"

		FakeServer.__init__(self, handle)


# ---------------------------------------------------------------- boxview

class KeyCodeTest(unittest.TestCase):

	def testNamesAndCodes(self):
		self.assertEqual(boxview.keyCode("OK"), 352)
		self.assertEqual(boxview.keyCode("menu"), 139)
		self.assertEqual(boxview.keyCode("1"), 2)
		self.assertEqual(boxview.keyCode("0"), 11)
		self.assertEqual(boxview.keyCode("352"), 352)

	def testUnknown(self):
		with self.assertRaises(ValueError):
			boxview.keyCode("selfdestruct")

	def testShellQuote(self):
		self.assertEqual(boxview.shellQuote("claude/feature-1"), "claude/feature-1")
		self.assertEqual(boxview.shellQuote("a b'c"), "'a b'\\''c'")


class BoxviewTestCase(unittest.TestCase):

	def setUp(self):
		self.fake = FakeOpenWebif()
		self.addCleanup(self.fake.stop)
		self.dir = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, self.dir)

	def runCli(self, *argv):
		return boxview.main(["--box", "127.0.0.1", "--port", str(self.fake.port),
			"--stream-port", str(self.fake.port), "--out-dir", self.dir] + list(argv))


class CommandsTest(BoxviewTestCase):

	def testShot(self):
		path = self.runCli("shot", "--mode", "osd", "--format", "jpg")
		self.assertEqual(readText(path), "JPEGDATA")
		self.assertTrue(path.startswith(self.dir))
		query = self.fake.requests[-1][1]
		self.assertEqual((query["mode"], query["format"], query["r"]), ("osd", "jpg", "1280"))

	def testShotToNamedFile(self):
		out = os.path.join(self.dir, "sub", "me.png")
		self.assertEqual(self.runCli("shot", "-o", out), out)
		self.assertTrue(os.path.isfile(out))

	def testKeysThenShot(self):
		path = self.runCli("key", "menu", "right", "ok", "--delay", "0", "--shot", "--settle", "0")
		commands = [query["command"] for p, query, _ in self.fake.requests if p == "/api/remotecontrol"]
		self.assertEqual(commands, ["139", "106", "352"])
		self.assertEqual(self.fake.paths()[-1], "/grab")
		self.assertTrue(os.path.isfile(path))

	def testLongPress(self):
		self.runCli("key", "power", "--long")
		self.assertEqual(self.fake.requests[-1][1], {"command": "116", "type": "long"})

	def testRecordFramesOnly(self):
		frames = self.runCli("record", "-s", "1", "--fps", "4", "--no-video")
		names = sorted(os.listdir(frames))
		self.assertGreaterEqual(len(names), 3)
		self.assertEqual(names[0], "frame_00001.jpg")

	@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
	def testRecordToMp4(self):
		jpg = os.path.join(self.dir, "src.jpg")
		subprocess.check_call(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
			"-i", "color=c=blue:s=65x37", "-frames:v", "1", jpg])
		with open(jpg, "rb") as f:
			self.fake.grabBytes = f.read()
		mp4 = self.runCli("record", "-s", "1", "--fps", "3")
		self.assertTrue(mp4.endswith(".mp4"))
		self.assertGreater(os.path.getsize(mp4), 0)

	def testClipSavesCurrentStream(self):
		path = self.runCli("clip", "-s", "0.5")
		self.assertIn("/" + SREF, self.fake.paths())
		with open(path, "rb") as f:
			self.assertEqual(f.read(1), b"\x47")

	def testInfo(self):
		status = self.runCli("info")
		self.assertEqual(status["currservice_name"], "RTE One")
		self.assertEqual(status["about"], {"imagedistro": "openatv"})

	def testUnreachableBox(self):
		with self.assertRaises(SystemExit) as cm:
			boxview.main(["--box", "127.0.0.1", "--port", "1", "--out-dir", self.dir, "shot"])
		self.assertIn("can't reach the box", str(cm.exception))


class AuthTest(unittest.TestCase):

	def testBasicAuthSent(self):
		box = boxview.Box("127.0.0.1", user="root", password="pw")
		fake = FakeOpenWebif(requireAuth=box.auth)
		self.addCleanup(fake.stop)
		box.port = fake.port
		self.assertEqual(box.grab(), b"JPEGDATA")

	def testLoginRequiredMessage(self):
		fake = FakeOpenWebif(requireAuth="Basic x")
		self.addCleanup(fake.stop)
		with self.assertRaises(SystemExit) as cm:
			boxview.Box("127.0.0.1", port=fake.port).grab()
		self.assertIn("BOXVIEW_USER", str(cm.exception))


class ServeTest(BoxviewTestCase):

	def setUp(self):
		BoxviewTestCase.setUp(self)
		box = boxview.Box("127.0.0.1", port=self.fake.port)
		self.view = ThreadingHTTPServer(("127.0.0.1", 0), boxview.makeViewHandler(box))
		threading.Thread(target=self.view.serve_forever, daemon=True).start()
		self.addCleanup(self.view.server_close)
		self.addCleanup(self.view.shutdown)
		self.base = "http://127.0.0.1:%d" % self.view.server_address[1]

	def fetch(self, path, method="GET"):
		request = urllib.request.Request(self.base + path, method=method)
		try:
			with OPENER.open(request, timeout=5) as response:
				return response.status, response.read()
		except urllib.error.HTTPError as err:
			return err.code, err.read()

	def testPage(self):
		code, body = self.fetch("/")
		self.assertEqual(code, 200)
		self.assertIn(b"/screen.jpg", body)
		self.assertIn(b"press('ok')", body)
		self.assertNotIn(b"{{", body)

	def testScreenModes(self):
		for path, mode in (("/screen.jpg", "all"), ("/osd.jpg", "osd"), ("/video.jpg", "video")):
			with self.subTest(path=path):
				self.assertEqual(self.fetch(path), (200, b"JPEGDATA"))
				self.assertEqual(self.fake.requests[-1][1]["mode"], mode)

	def testKey(self):
		self.assertEqual(self.fetch("/key/ok", "POST")[0], 200)
		self.assertEqual(self.fake.requests[-1][1]["command"], "352")
		self.assertEqual(self.fetch("/key/bogus", "POST")[0], 400)
		self.assertEqual(self.fetch("/key/ok")[0], 404)  # GET can't press

	def testInfoAnd404(self):
		self.assertEqual(json.loads(self.fetch("/info")[1])["currservice_name"], "RTE One")
		self.assertEqual(self.fetch("/nope")[0], 404)

	def testBoxErrorIs502(self):
		self.fake.stop()
		self.assertEqual(self.fetch("/screen.jpg")[0], 502)


# ---------------------------------------------------------------- box-update.sh

# The fake opkg drains stdin like a prompting command would, to prove the
# script survives being piped into sh.
FAKE_OPKG = """#!/bin/sh
cat >/dev/null
echo "opkg $*" >> "$CALLS"
for arg; do case "$arg" in *.ipk) basename "$arg" >> "$CALLS.ipks";; esac; done
if [ "$1" = status ] && [ -z "${NOT_INSTALLED:-}" ]; then echo "Status: install ok installed"; fi
exit 0
"""
FAKE_LOG = """#!/bin/sh
echo "$(basename "$0") $*" >> "$CALLS"
"""
# ssh root@box COMMAND -> run COMMAND here, stdin passed through.
FAKE_SSH = """#!/bin/sh
echo "ssh $1" >> "$CALLS"
shift
exec sh -c "$1"
"""


def branchTarball(top):
	"""A tarball shaped like GitHub's branch archives, built from this tree."""
	buf = io.BytesIO()
	with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": COMMIT}) as tar:
		for rel in ("VERSION", "src/plugin/Halo", "src/skin/Halo"):
			tar.add(os.path.join(ROOT, rel), arcname=top + "/" + rel,
				filter=lambda info: None if "__pycache__" in info.name else info)
	return buf.getvalue()


class FakeGitHub(FakeServer):

	def __init__(self, packages):
		"""packages: {file name: bytes} for the latest release."""
		self.files = {
			"/%s/archive/refs/heads/main.tar.gz" % REPO: branchTarball("MartinEnigma2-main"),
			"/%s/archive/refs/heads/claude/feature.tar.gz" % REPO: branchTarball("MartinEnigma2-claude-feature"),
			"/%s/main/src/plugin/Halo/updatecore.py" % REPO: readText(os.path.join(ROOT, "src", "plugin", "Halo", "updatecore.py")).encode(),
		}
		for name, data in packages.items():
			self.files["/assets/" + name] = data
		sums = "".join("%s  %s\n" % (hashlib.sha256(data).hexdigest(), name) for name, data in packages.items())
		self.files["/assets/SHA256SUMS"] = sums.encode()
		self.releaseAssets = sorted(packages) + ["SHA256SUMS"]

		def handle(path, query, headers):
			if path == "/repos/%s/releases/latest" % REPO:
				return 200, json.dumps({"tag_name": "v9.9.9", "draft": False, "prerelease": False, "assets": [
					{"name": name, "browser_download_url": self.url + "/assets/" + name} for name in self.releaseAssets]}).encode()
			body = self.files.get(path)
			return (200, body) if body is not None else (404, b"")

		FakeServer.__init__(self, handle)


@unittest.skipUnless(SHELL and shutil.which("curl"), "needs sh and curl")
class BoxUpdateTest(unittest.TestCase):

	PACKAGES = {"enigma2-plugin-extensions-halo_9.9.9_all.ipk": b"PLUGIN", "enigma2-plugin-skins-halo_9.9.9_all.ipk": b"SKIN"}

	def setUp(self):
		self.github = FakeGitHub(dict(self.PACKAGES))
		self.addCleanup(self.github.stop)
		self.tmp = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, self.tmp)

		self.bin = os.path.join(self.tmp, "bin")
		os.mkdir(self.bin)
		for name, body in (("opkg", FAKE_OPKG), ("init", FAKE_LOG), ("sleep", FAKE_LOG), ("ssh", FAKE_SSH)):
			path = os.path.join(self.bin, name)
			with open(path, "w") as f:
				f.write(body)
			os.chmod(path, 0o755)

		# An installed release: plugin with its release.json, skin, version file.
		self.plugin = os.path.join(self.tmp, "Plugins", "Halo")
		self.skin = os.path.join(self.tmp, "skins", "Halo")
		os.makedirs(os.path.join(self.plugin, "__pycache__"))
		os.makedirs(self.skin)
		shutil.copy(os.path.join(ROOT, "src", "plugin", "Halo", "updatecore.py"), self.plugin)
		with open(os.path.join(self.plugin, "release.json"), "w") as f:
			f.write(json.dumps({"repo": REPO, "version": "0.0.1"}, indent=1) + "\n")
		self.versionFile = os.path.join(self.tmp, "halo-version")
		with open(self.versionFile, "w") as f:
			f.write("0.0.1\n")
		self.calls = os.path.join(self.tmp, "calls")
		open(self.calls, "w").close()

	def env(self, **extra):
		env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
		env.update(PATH=self.bin + os.pathsep + env["PATH"], NO_PROXY="127.0.0.1", no_proxy="127.0.0.1",
			HALO_GITHUB=self.github.url, HALO_RAW=self.github.url,
			HALO_API_LATEST=self.github.url + "/repos/%s/releases/latest",
			HALO_PLUGIN_DIR=self.plugin, HALO_SKIN_DIR=self.skin, HALO_VERSION_FILE=self.versionFile,
			CALLS=self.calls, BOXVIEW_SSH=os.path.join(self.bin, "ssh"), **extra)
		return env

	def runScript(self, *args, piped=False, **env):
		if piped:  # like `wget -qO- .../box-update.sh | sh -s -- ARGS`
			with open(SCRIPT, "rb") as f:
				return subprocess.run([SHELL, "-s", "--"] + list(args), stdin=f, env=self.env(**env),
					capture_output=True, text=True, timeout=60)
		return subprocess.run([SHELL, SCRIPT] + list(args), stdin=subprocess.DEVNULL, env=self.env(**env),
			capture_output=True, text=True, timeout=60)

	def runBoxview(self, *args):
		return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "boxview.py"), "--box", "192.0.2.1"] + list(args),
			stdin=subprocess.DEVNULL, env=self.env(), capture_output=True, text=True, timeout=120)

	def callsMade(self):
		return readText(self.calls).splitlines()

	def installedIpks(self):
		path = self.calls + ".ipks"
		return readText(path).split() if os.path.exists(path) else []

	def testReleaseVerifiesChecksumsAndReinstalls(self):
		result = self.runScript("--no-restart")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("checksum OK", result.stdout)
		installs = [c for c in self.callsMade() if c.startswith("opkg install")]
		self.assertEqual(len(installs), 1)
		self.assertIn("--force-reinstall", installs[0])
		self.assertEqual(sorted(self.installedIpks()), sorted(self.PACKAGES))

	def testReleaseRefusesBadChecksum(self):
		self.github.files["/assets/enigma2-plugin-skins-halo_9.9.9_all.ipk"] = b"TAMPERED"
		result = self.runScript("--no-restart")
		self.assertNotEqual(result.returncode, 0)
		self.assertIn("Checksum mismatch", result.stderr)
		self.assertEqual(self.installedIpks(), [])

	def testReleaseRefusesMissingChecksum(self):
		self.github.releaseAssets.remove("SHA256SUMS")
		result = self.runScript("--no-restart")
		self.assertNotEqual(result.returncode, 0)
		self.assertIn("No checksum", result.stderr)
		self.assertEqual(self.installedIpks(), [])

	def testReleaseWithoutHaloInstalledFetchesUpdatecore(self):
		os.remove(os.path.join(self.plugin, "updatecore.py"))
		os.remove(os.path.join(self.plugin, "release.json"))
		result = self.runScript("--no-restart")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("/%s/main/src/plugin/Halo/updatecore.py" % REPO, self.github.paths())

	def testBranchInstall(self):
		result = self.runScript("--branch", "main", "--no-restart")
		self.assertEqual(result.returncode, 0, result.stderr)
		expected = repoVersion() + "+git.0123456"
		for name in ("plugin.py", "Home.py", "Updater.py", "updatecore.py"):
			self.assertTrue(os.path.isfile(os.path.join(self.plugin, name)), name)
		self.assertTrue(os.path.isfile(os.path.join(self.skin, "skin.xml")))
		self.assertEqual(readText(self.versionFile).strip(), expected)
		release = json.loads(readText(os.path.join(self.plugin, "release.json")))
		self.assertEqual(release, {"repo": REPO, "version": expected})
		self.assertIn("Installed main (%s)." % expected, result.stdout)
		# The updater reads a branch build as its base version, so it won't replace it with the same release.
		sys.path.insert(0, self.plugin)
		try:
			import updatecore
			self.assertEqual(updatecore.parseVersion(expected), updatecore.parseVersion(repoVersion()))
			self.assertFalse(updatecore.isNewer("v" + repoVersion(), expected))
		finally:
			sys.path.remove(self.plugin)

	def testBranchNameWithSlash(self):
		result = self.runScript("--branch", "claude/feature", "--no-restart")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertTrue(os.path.isfile(os.path.join(self.plugin, "Home.py")))

	def testBranchWithoutSkinInstalled(self):
		shutil.rmtree(self.skin)
		result = self.runScript("--branch", "main", "--no-restart")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("updated the plugin only", result.stdout)
		self.assertFalse(os.path.exists(self.skin))

	def testBranchRequiresInstalledRelease(self):
		result = self.runScript("--branch", "main", NOT_INSTALLED="1")
		self.assertEqual(result.returncode, 1)
		self.assertIn("Install a Halo release first", result.stderr)
		self.assertFalse(os.path.exists(os.path.join(self.plugin, "Home.py")))

	def testUnknownBranch(self):
		result = self.runScript("--branch", "nope", "--no-restart")
		self.assertEqual(result.returncode, 1)
		self.assertIn("Download failed", result.stderr)
		self.assertEqual(readText(self.versionFile).strip(), "0.0.1")

	def testRepoOption(self):
		result = self.runScript("--branch", "main", "--repo", "someone/fork", "--no-restart")
		self.assertEqual(result.returncode, 1)
		self.assertIn("/someone/fork/archive/refs/heads/main.tar.gz", result.stderr)

	def testRestartsByDefault(self):
		result = self.runScript("--branch", "main")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.callsMade()[-3:], ["init 4", "sleep 3", "init 3"])

	def testPipedIntoShSurvivesStdinReaders(self):
		result = self.runScript("--branch", "main", piped=True)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.callsMade()[-3:], ["init 4", "sleep 3", "init 3"])

	def testBadOption(self):
		result = self.runScript("--frobnicate")
		self.assertEqual(result.returncode, 2)
		self.assertIn("unknown option", result.stderr)

	def testBoxviewUpdateRunsScriptOverSsh(self):
		result = self.runBoxview("update", "--branch", "claude/feature", "--no-restart")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertIn("ssh root@192.0.2.1", self.callsMade())
		self.assertIn("Installed claude/feature", result.stdout)

	def testBoxviewDeployInstallsWorkingCopy(self):
		result = self.runBoxview("deploy", "--version", "1.2.3+dev.test")
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(sorted(self.installedIpks()), [
			"enigma2-plugin-extensions-halo_1.2.3+dev.test_all.ipk",
			"enigma2-plugin-skins-halo_1.2.3+dev.test_all.ipk"])
		install = [c for c in self.callsMade() if c.startswith("opkg install")][0]
		self.assertIn("--force-reinstall", install)
		self.assertEqual(self.callsMade()[-3:], ["init 4", "sleep 3", "init 3"])
		for name in self.installedIpks():
			self.assertFalse(os.path.exists("/tmp/" + name), "copied package left in /tmp")

	def testBoxviewDeployFailureIsReported(self):
		with open(os.path.join(self.bin, "opkg"), "w") as f:
			f.write("#!/bin/sh\ncat >/dev/null\nexit 1\n")
		result = self.runBoxview("deploy", "--no-restart")
		for name in os.listdir("/tmp"):
			if name.startswith("enigma2-plugin-") and "+dev." in name:
				os.remove(os.path.join("/tmp", name))
		self.assertEqual(result.returncode, 1)
		self.assertIn("command on the box failed", result.stderr)


if __name__ == "__main__":
	unittest.main()

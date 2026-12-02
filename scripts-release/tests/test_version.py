"""Tests for scripts-release/version.py: check, config, rc, dev, bump, deb-version, matrix, products.

A fake repo root is built in a temp dir for every test: release/config.json,
release/matrix.json and versions/. The prefixed two-product root is the
reference's; the bare single-product root (product_prefix false) is this
repo's. The git tests run git init in a temp dir; nothing touches the
network or this checkout.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import version  # noqa: E402

FLAVORS = {
    'vertex': ['vertex_jetson-orin-nx-a603-8gb_release', 'vertex_jetson-orin-nx-a603-8gb_release-hardened'],
    'aggregator': ['aggregator_jetson-orin-nx-a603-8gb_release'],
    'ds': ['ds_ds-arm64_release'],
}
DEBS = ['ds-ais-publisher', 'ds-announcer', 'ds-controller', 'ds-cot-xlate', 'ds-gps-publisher', 'ds-interpreter',
        'ds-mqtt-xlate', 'ds-planner', 'ds-processing', 'ds-sdr', 'ds-services', 'ds-utils']
PROBE = {'deb': 'ds-utils', 'path': './usr/include/utils/version_config.h', 'pattern': '#define DS_VERSION "{version}"'}
DEBS_ARTIFACT = {'kind': 'debs', 'debs': DEBS, 'deb_arch': 'arm64', 'deb_version_rule': 'recipe-pv'}
# A single-product config of the debs kind, as the fixture writes it (the shape the
# sensor-portal repo uses; this repo's own config is the install-trees kind).
DS_CONFIG = {'products': ['ds'], 'product_prefix': False, 'bookkeeping_files': ['.github/sdk.env'],
             'artifact': DEBS_ARTIFACT, 'version_probe': PROBE}
# The install-trees kind: one tarball with a directory per service plus the info file.
TREES_ARTIFACT = {'kind': 'install-trees', 'services': DEBS, 'info_file': 'sdk-build-info.txt'}
TREES_PROBE = {'path': './ds-cot-xlate/opt/ds/bin/cot-xlate', 'pattern': '{version}'}
TREES_CONFIG = {'products': ['ds'], 'product_prefix': False, 'bookkeeping_files': ['.github/sdk.env'],
                'artifact': TREES_ARTIFACT, 'version_probe': TREES_PROBE}


def make_root(d, products=('vertex', 'aggregator'), versions=None, matrix=None, config=None):
    """Write a minimal repo root. versions and matrix default to a consistent set; config
    defaults to {"products": [...]} (the prefixed mode), DS_CONFIG is the bare one."""
    versions = {p: '0.0.1' for p in products} if versions is None else versions
    matrix = {p: FLAVORS[p] for p in products} if matrix is None else matrix
    config = {'products': list(products)} if config is None else config
    os.makedirs(os.path.join(d, 'release'))
    os.makedirs(os.path.join(d, 'versions'))
    with open(os.path.join(d, 'release/config.json'), 'w') as f:
        json.dump(config, f)
    with open(os.path.join(d, 'release/matrix.json'), 'w') as f:
        json.dump({'products': {p: {'flavors': fl} for p, fl in matrix.items()}}, f)
    for p, v in versions.items():
        with open(os.path.join(d, 'versions', p), 'w') as f:
            f.write(v if v.endswith('\n') or v == '' else v + '\n')
    with open(os.path.join(d, 'versions/README.md'), 'w') as f:
        f.write('# versions\n')
    return d


def make_ds_root(d, **kw):
    """The bare single-product root: product ds, product_prefix false, the deb keys set."""
    return make_root(d, products=('ds',), config=dict(DS_CONFIG, **kw))


def quiet_main(*args):
    """version.main() with its output swallowed (the exit code is what the test checks)."""
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return version.main(list(args))


def git(d, *args):
    return subprocess.run(['git', '-C', d, *args], check=True, capture_output=True, text=True).stdout.strip()


def make_repo(d, commits):
    git(d, 'init', '-q', '-b', 'vertex/main')
    git(d, 'config', 'user.email', 'test@example.com')
    git(d, 'config', 'user.name', 'test')
    git(d, 'config', 'commit.gpgsign', 'false')
    for i in range(commits):
        with open(os.path.join(d, 'tracked.txt'), 'a') as f:
            f.write(f'{i}\n')
        git(d, 'add', 'tracked.txt')
        git(d, 'commit', '-q', '-m', f'commit {i}')
    return git(d, 'rev-parse', 'HEAD')


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_consistent_root_passes(self):
        make_root(self.root)
        self.assertEqual(version.check(self.root), [])
        self.assertEqual(quiet_main('check', self.root), 0)

    def test_readme_is_ignored(self):
        make_root(self.root)
        self.assertEqual(version.check(self.root), [])

    def test_missing_versions_file(self):
        make_root(self.root, versions={'vertex': '0.0.1'})
        errors = version.check(self.root)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('versions/aggregator: missing', errors[0])
        self.assertEqual(quiet_main('check', self.root), 1)

    def test_v_prefix_rejected(self):
        make_root(self.root, versions={'vertex': 'v1.0.0', 'aggregator': '0.0.1'})
        errors = version.check(self.root)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('versions/vertex', errors[0])
        self.assertIn("'v1.0.0'", errors[0])

    def test_build_metadata_rejected(self):
        make_root(self.root, versions={'vertex': '1.0.0+x', 'aggregator': '0.0.1'})
        errors = version.check(self.root)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('versions/vertex', errors[0])

    def test_prerelease_suffix_and_leading_zero_rejected(self):
        for bad in ('1.0.0-rc.1', '01.0.0', '1.0', '', '1.0.0\n1.0.1'):
            with self.subTest(bad=bad):
                tmp = tempfile.TemporaryDirectory()
                make_root(tmp.name, versions={'vertex': bad, 'aggregator': '0.0.1'})
                errors = version.check(tmp.name)
                self.assertTrue(any('versions/vertex' in e for e in errors), (bad, errors))
                tmp.cleanup()

    def test_extra_versions_file_rejected(self):
        make_root(self.root, versions={'vertex': '0.0.1', 'aggregator': '0.0.1', 'stray': '0.0.1'})
        errors = version.check(self.root)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('versions/stray', errors[0])

    def test_matrix_flavor_shape(self):
        for bad in ('vertex', 'vertex_a603', 'vertex_a603_release_extra', 'Vertex_a603_release', 'vertex__release'):
            with self.subTest(bad=bad):
                tmp = tempfile.TemporaryDirectory()
                make_root(tmp.name, matrix={'vertex': FLAVORS['vertex'] + [bad], 'aggregator': FLAVORS['aggregator']})
                errors = version.check(tmp.name)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f'flavor {bad} is not <product>_<machine>_<type>', errors[0])
                tmp.cleanup()

    def test_matrix_flavor_under_wrong_product(self):
        matrix = {'vertex': FLAVORS['vertex'],
                  'aggregator': FLAVORS['aggregator'] + ['vertex_jetson-orin-nx-a603-8gb_release']}
        make_root(self.root, matrix=matrix)
        errors = version.check(self.root)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('listed under product aggregator', errors[0])

    def test_matrix_product_set_differs(self):
        make_root(self.root, matrix={'vertex': FLAVORS['vertex']})
        errors = version.check(self.root)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('release/matrix.json', errors[0])

    def test_missing_config(self):
        os.makedirs(os.path.join(self.root, 'release'))
        self.assertEqual(version.check(self.root), ['release/config.json: missing'])

    def test_bad_product_name(self):
        make_root(self.root, products=('Vertex', 'aggregator'), versions={'Vertex': '0.0.1', 'aggregator': '0.0.1'},
                  matrix={'Vertex': [], 'aggregator': []})
        errors = version.check(self.root)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("'Vertex'", errors[0])

    def test_bare_root_passes(self):
        make_ds_root(self.root)
        self.assertEqual(version.check(self.root), [])
        self.assertEqual(quiet_main('check', self.root), 0)

    def test_bare_flavor_under_wrong_product(self):
        make_root(self.root, products=('ds',), config=DS_CONFIG, matrix={'ds': ['vertex_ds-arm64_release']})
        errors = version.check(self.root)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('flavor vertex_ds-arm64_release is listed under product ds', errors[0])


class ConfigTests(unittest.TestCase):
    """release/config.json validation and the defaults `config` fills in."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, doc):
        shutil.rmtree(self.root)
        os.makedirs(os.path.join(self.root, 'release'))
        with open(os.path.join(self.root, 'release/config.json'), 'w') as f:
            json.dump(doc, f)

    def test_defaults(self):
        self.write({'products': ['vertex', 'aggregator']})
        self.assertEqual(version.config(self.root), {
            'products': ['vertex', 'aggregator'], 'product_prefix': True, 'bookkeeping_files': [],
            'artifact': {'kind': 'debs', 'debs': [], 'deb_arch': '', 'deb_version_rule': 'recipe-pv'},
            'version_probe': None})
        self.assertTrue(version.product_prefix(self.root))
        self.assertEqual(version.products(self.root), ['vertex', 'aggregator'])

    def test_ds_config(self):
        self.write(DS_CONFIG)
        self.assertEqual(version.config(self.root), DS_CONFIG)
        self.assertFalse(version.product_prefix(self.root))

    def test_install_trees_config(self):
        self.write(TREES_CONFIG)
        self.assertEqual(version.config(self.root), TREES_CONFIG)
        # a debs-kind artifact fills in its defaults; install-trees has none to fill
        self.write({'products': ['ds'], 'artifact': {'kind': 'debs', 'debs': ['ds-utils'], 'deb_arch': 'arm64'}})
        self.assertEqual(version.config(self.root)['artifact'],
                         {'kind': 'debs', 'debs': ['ds-utils'], 'deb_arch': 'arm64', 'deb_version_rule': 'recipe-pv'})

    def test_kinds_do_not_mix(self):
        mixed = [
            # debs keys under install-trees, and the other way round
            (dict(TREES_ARTIFACT, debs=['ds-utils']), 'belong to another kind'),
            (dict(TREES_ARTIFACT, deb_arch='arm64'), 'belong to another kind'),
            (dict(DEBS_ARTIFACT, services=DEBS), 'belong to another kind'),
            (dict(DEBS_ARTIFACT, info_file='x'), 'belong to another kind'),
            # the old flat shape is refused, naming where the keys went
            ({'kind': 'debs'}, '"artifact"'),
        ]
        for art, needle in mixed[:-1]:
            with self.subTest(artifact=art):
                self.write({'products': ['ds'], 'artifact': art})
                with self.assertRaises(version.CheckError) as cm:
                    version.config(self.root)
                self.assertIn(needle, str(cm.exception))
        for legacy in ({'debs': DEBS, 'deb_arch': 'arm64'}, {'deb_version_rule': 'recipe-pv'},
                       {'artifact': TREES_ARTIFACT, 'debs': DEBS}):
            with self.subTest(legacy=legacy):
                self.write(dict({'products': ['ds']}, **legacy))
                with self.assertRaises(version.CheckError) as cm:
                    version.config(self.root)
                self.assertIn('moved under "artifact"', str(cm.exception))
        # a probe of the wrong shape for the kind
        for art, probe in ((TREES_ARTIFACT, PROBE), (DEBS_ARTIFACT, TREES_PROBE)):
            with self.subTest(artifact=art['kind'], probe=sorted(probe)):
                self.write({'products': ['ds'], 'artifact': art, 'version_probe': probe})
                with self.assertRaises(version.CheckError) as cm:
                    version.config(self.root)
                self.assertIn('version_probe', str(cm.exception))

    def test_two_products_without_prefix_refused(self):
        self.write({'products': ['vertex', 'aggregator'], 'product_prefix': False})
        with self.assertRaises(version.CheckError) as cm:
            version.config(self.root)
        self.assertIn('exactly one product', str(cm.exception))
        self.assertIn('exactly one product', version.check(self.root)[0])

    def test_refusals(self):
        bad = [
            ({'products': ['ds'], 'product_prefix': 'no'}, 'product_prefix'),
            ({'products': ['ds'], 'bookkeeping_files': '.github/yocto-ci.env'}, 'bookkeeping_files'),
            ({'products': ['ds'], 'bookkeeping_files': ['/etc/x']}, 'repo-relative'),
            ({'products': ['ds'], 'bookkeeping_files': ['../x']}, 'repo-relative'),
            ({'products': ['ds'], 'bookkeeping_files': ['versions/ds']}, 'outside versions/'),
            ({'products': ['ds'], 'bookkeeping_files': ['a', 'a']}, 'duplicate'),
            ({'products': ['ds'], 'artifact': 'debs'}, '"artifact"'),
            ({'products': ['ds'], 'artifact': {}}, '"artifact"'),
            ({'products': ['ds'], 'artifact': {'kind': 'rpms'}}, 'artifact.kind'),
            ({'products': ['ds'], 'artifact': {'kind': 'debs', 'extra': 1}}, 'unknown artifact key'),
            ({'products': ['ds'], 'artifact': {'kind': 'debs', 'debs': ['ds-utils', 'ds-utils'], 'deb_arch': 'arm64'}}, 'duplicate'),
            ({'products': ['ds'], 'artifact': {'kind': 'debs', 'debs': ['DS-Utils'], 'deb_arch': 'arm64'}}, 'DS-Utils'),
            ({'products': ['ds'], 'artifact': {'kind': 'debs', 'debs': ['ds-utils']}}, 'deb_arch'),
            ({'products': ['ds'], 'artifact': {'kind': 'debs', 'debs': ['ds-utils'], 'deb_arch': 'ARM 64'}}, 'deb_arch'),
            ({'products': ['ds'], 'artifact': {'kind': 'debs', 'deb_version_rule': 'pv'}}, 'deb_version_rule'),
            ({'products': ['ds'], 'artifact': {'kind': 'debs', 'debs': ['ds-utils'], 'deb_arch': 'arm64'},
              'version_probe': {'deb': 'ds-utils', 'path': 'x'}}, 'version_probe'),
            ({'products': ['ds'], 'artifact': {'kind': 'debs', 'debs': ['ds-utils'], 'deb_arch': 'arm64'},
              'version_probe': {'deb': 'ds-sdr', 'path': 'x', 'pattern': '{version}'}}, 'not in artifact.debs'),
            ({'products': ['ds'], 'artifact': {'kind': 'debs', 'debs': ['ds-utils'], 'deb_arch': 'arm64'},
              'version_probe': {'deb': 'ds-utils', 'path': 'x', 'pattern': 'DS_VERSION'}}, '{version}'),
            ({'products': ['ds'], 'artifact': {'kind': 'install-trees', 'services': DEBS}}, 'needs info_file'),
            ({'products': ['ds'], 'artifact': {'kind': 'install-trees', 'info_file': 'i.txt'}}, 'needs services'),
            ({'products': ['ds'], 'artifact': {'kind': 'install-trees', 'services': [], 'info_file': 'i.txt'}}, 'at least one service'),
            ({'products': ['ds'], 'artifact': {'kind': 'install-trees', 'services': ['ds-utils', 'ds-utils'], 'info_file': 'i.txt'}}, 'duplicate'),
            ({'products': ['ds'], 'artifact': {'kind': 'install-trees', 'services': ['ds-utils'], 'info_file': 'a/i.txt'}}, 'info_file'),
            ({'products': ['ds'], 'artifact': {'kind': 'install-trees', 'services': ['ds-utils'], 'info_file': 'ds-utils'}}, 'also listed in services'),
            ({'products': ['ds'], 'artifact': TREES_ARTIFACT, 'version_probe': {'path': 'x', 'pattern': 'v'}}, '{version}'),
            ({'products': ['ds'], 'extra': 1}, 'unknown key'),
            ({'products': []}, 'products'),
            (['ds'], 'object'),
        ]
        for doc, needle in bad:
            with self.subTest(doc=doc):
                self.write(doc)
                with self.assertRaises(version.CheckError) as cm:
                    version.config(self.root)
                self.assertIn(needle, str(cm.exception))

    def test_config_cli(self):
        self.write(DS_CONFIG)
        r = subprocess.run([sys.executable, version.__file__, '--root', self.root, 'config'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), DS_CONFIG)
        for key, want in (('product_prefix', 'false'), ('artifact', json.dumps(DEBS_ARTIFACT)),
                          ('version_probe', json.dumps(PROBE)), ('bookkeeping_files', json.dumps(['.github/sdk.env']))):
            r = subprocess.run([sys.executable, version.__file__, '--root', self.root, 'config', '--key', key],
                               capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, want), r.stderr)
        self.write({'products': ['vertex', 'aggregator'], 'product_prefix': False})
        r = subprocess.run([sys.executable, version.__file__, '--root', self.root, 'config'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, '')
        self.assertIn('exactly one product', r.stderr)


class StringTests(unittest.TestCase):
    def test_rc_and_dev_format(self):
        sha = '0123456789abcdef0123456789abcdef01234567'
        self.assertEqual(version.rc_version('1.0.0', 42, sha), '1.0.0-rc.42.github-0123456')
        self.assertEqual(version.dev_version('1.0.0', 42, sha, False), '1.0.0-dev.42.g0123456')
        self.assertEqual(version.dev_version('1.0.0', 42, sha, True), '1.0.0-dev.42.g0123456.dirty')

    def test_strings_are_lowercase_without_plus(self):
        for s in ('1.0.0-rc.42.github-0123456', '1.0.0-dev.42.g0123456.dirty', '1.0.0'):
            self.assertEqual(version.checked_string(s), s)
        for s in ('1.0.0+x', '1.0.0-RC.1', 'v1.0.0', '1.0.0-rc.1.github-ABCDEF0'):
            with self.assertRaises(version.CheckError):
                version.checked_string(s)

    def test_bump(self):
        self.assertEqual(version.bump('1.2.3', 'major'), '2.0.0')
        self.assertEqual(version.bump('1.2.3', 'minor'), '1.3.0')
        self.assertEqual(version.bump('1.2.3', 'patch'), '1.2.4')
        self.assertEqual(version.bump('0.0.1', 'major'), '1.0.0')
        with self.assertRaises(ValueError):
            version.bump('1.2.3', 'release')

    def test_deb_version(self):
        self.assertEqual(version.deb_version('1.1.0'), '1.1.0')
        self.assertEqual(version.deb_version('1.1.0-rc.5.github-abc1234'), '1.1.0~rc.5.github.abc1234')
        self.assertEqual(version.deb_version('1.1.0-dev.3.gabc1234.dirty'), '1.1.0~dev.3.gabc1234.dirty')
        for bad in ('v1.0.0', '1.0.0+x', '1.0.0-RC.1', '1.0'):
            with self.subTest(bad=bad), self.assertRaises(version.CheckError):
                version.deb_version(bad)

    @unittest.skipUnless(shutil.which('dpkg'), 'dpkg --compare-versions is not available')
    def test_deb_version_orders_like_semver(self):
        """dev < rc.N < rc.N+1 < release, the order ds-ota applies, under dpkg --compare-versions."""
        sha = 'abc1234'
        chain = ['1.1.0-dev.3.g' + sha, '1.1.0-rc.9.github-' + sha, '1.1.0-rc.10.github-' + sha, '1.1.0']
        debs = [version.deb_version(v) for v in chain]
        for lo, hi in zip(debs, debs[1:]):
            with self.subTest(lo=lo, hi=hi):
                r = subprocess.run(['dpkg', '--compare-versions', lo, 'lt', hi])
                self.assertEqual(r.returncode, 0, f'{lo} is not lt {hi}')
        # the next pending version sorts above the previous release
        self.assertEqual(subprocess.run(['dpkg', '--compare-versions', '1.1.0', 'lt', version.deb_version('1.1.1-rc.1.github-' + sha)]).returncode, 0)


class GitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_root(self.tmp.name)
        self.head = make_repo(self.root, 3)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        r = subprocess.run([sys.executable, version.__file__, '--root', self.root, *args],
                           capture_output=True, text=True)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def test_rc_counts_commits_of_the_sha(self):
        rc, out, err = self.run_cli('rc', 'vertex')
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, f'0.0.1-rc.3.github-{self.head[:7]}')
        parent = git(self.root, 'rev-parse', 'HEAD~1')
        rc, out, err = self.run_cli('rc', 'vertex', '--sha', parent)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, f'0.0.1-rc.2.github-{parent[:7]}')

    def test_rc_unknown_product_or_sha(self):
        rc, out, err = self.run_cli('rc', 'ghost')
        self.assertEqual(rc, 1)
        self.assertIn("no product 'ghost'", err)
        rc, out, err = self.run_cli('rc', 'vertex', '--sha', 'nosuchref')
        self.assertEqual(rc, 1)
        self.assertEqual(out, '')

    def test_rc_with_separate_git_dir(self):
        other = tempfile.TemporaryDirectory()
        head = make_repo(other.name, 5)
        rc, out, err = self.run_cli('rc', 'aggregator', '--git-dir', other.name)
        other.cleanup()
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, f'0.0.1-rc.5.github-{head[:7]}')

    def test_dev_clean_and_dirty(self):
        rc, out, err = self.run_cli('dev', 'vertex')
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, f'0.0.1-dev.3.g{self.head[:7]}')
        with open(os.path.join(self.root, 'tracked.txt'), 'a') as f:
            f.write('dirty\n')
        rc, out, err = self.run_cli('dev', 'vertex')
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, f'0.0.1-dev.3.g{self.head[:7]}.dirty')

    def test_dev_ignores_untracked_files(self):
        with open(os.path.join(self.root, 'untracked.txt'), 'w') as f:
            f.write('x\n')
        rc, out, err = self.run_cli('dev', 'vertex')
        self.assertEqual(rc, 0, err)
        self.assertFalse(out.endswith('.dirty'), out)

    def test_bump_rewrites_file(self):
        rc, out, err = self.run_cli('bump', 'vertex', 'minor')
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, '0.1.0')
        with open(os.path.join(self.root, 'versions/vertex')) as f:
            self.assertEqual(f.read(), '0.1.0\n')
        with open(os.path.join(self.root, 'versions/aggregator')) as f:
            self.assertEqual(f.read(), '0.0.1\n')
        rc, out, err = self.run_cli('bump', 'vertex', 'release')
        self.assertEqual(rc, 2)

    def test_matrix_and_products(self):
        rc, out, err = self.run_cli('matrix', 'vertex')
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out), FLAVORS['vertex'])
        rc, out, err = self.run_cli('matrix', 'ghost')
        self.assertEqual(rc, 1)
        rc, out, err = self.run_cli('products')
        self.assertEqual(out.splitlines(), ['vertex', 'aggregator'])
        rc, out, err = self.run_cli('products', '--json')
        self.assertEqual(json.loads(out), ['vertex', 'aggregator'])

    def test_rc_refuses_bad_versions_file(self):
        with open(os.path.join(self.root, 'versions/vertex'), 'w') as f:
            f.write('v0.0.1\n')
        rc, out, err = self.run_cli('rc', 'vertex')
        self.assertEqual(rc, 1)
        self.assertEqual(out, '')
        self.assertIn('versions/vertex', err)

    def test_deb_version_cli(self):
        rc, out, err = self.run_cli('deb-version', '0.0.1-rc.3.github-' + self.head[:7])
        self.assertEqual((rc, out), (0, '0.0.1~rc.3.github.' + self.head[:7]), err)
        rc, out, err = self.run_cli('deb-version', '1.0.0+x')
        self.assertEqual((rc, out), (1, ''))
        self.assertIn('not lowercase X.Y.Z', err)


class BareRootGitTests(unittest.TestCase):
    """The same CLI on this repo's shape: one product, product_prefix false."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_ds_root(self.tmp.name)
        self.head = make_repo(self.root, 2)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        r = subprocess.run([sys.executable, version.__file__, '--root', self.root, *args],
                           capture_output=True, text=True)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def test_rc_bump_matrix_products(self):
        rc, out, err = self.run_cli('rc', 'ds')
        self.assertEqual((rc, out), (0, f'0.0.1-rc.2.github-{self.head[:7]}'), err)
        rc, out, err = self.run_cli('bump', 'ds', 'major')
        self.assertEqual((rc, out), (0, '1.0.0'), err)
        rc, out, err = self.run_cli('matrix', 'ds')
        self.assertEqual(json.loads(out), FLAVORS['ds'])
        rc, out, err = self.run_cli('products')
        self.assertEqual(out, 'ds')
        rc, out, err = self.run_cli('check')
        self.assertEqual(rc, 0, err)
        self.assertIn('ok (ds)', out)


def write_config(root, doc):
    with open(os.path.join(root, 'release/config.json'), 'w') as f:
        json.dump(doc, f)


DROP = object()


def merge_up_block(**changes):
    """A complete, valid merge_up block; changes are a__b paths -> value (DROP removes the key)."""
    block = {
        'finish': {'strict': False, 'required_checks': ['pr-checks'],
                   'check_sources': {'pr-checks': {'workflow': '.github/workflows/pr-checks.yml'}}, 'wait_minutes': 15},
        'never_auto': ['.github/workflows/**', '*sudoers*'],
    }
    for path, value in changes.items():
        *parents, leaf = path.split('__')
        obj = block
        for part in parents:
            obj = obj[part]
        if value is DROP:
            del obj[leaf]
        else:
            obj[leaf] = value
    return block


class MergeUpConfigTests(unittest.TestCase):
    """The merge_up block of release/config.json (ENG-2234)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = make_ds_root(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def doc(self, block):
        return dict(DS_CONFIG, merge_up=block)

    def refused(self, doc, *needles):
        write_config(self.root, doc)
        with self.assertRaises(version.CheckError) as cm:
            version.config(self.root)
        for needle in needles:
            self.assertIn(needle, str(cm.exception))
        # the same violation fails `check` (pr-checks) and every caller of products() and merge_up()
        self.assertEqual(version.check(self.root), [str(cm.exception)])
        for reader in (version.products, version.merge_up, version.product_prefix):
            with self.assertRaises(version.CheckError):
                reader(self.root)

    def bad_block(self, needle, **changes):
        self.refused(self.doc(merge_up_block(**changes)), needle)

    def test_without_the_block_every_default_is_filled_in(self):
        self.assertEqual(version.merge_up(self.root), {
            'finish': {'strict': False, 'required_checks': [], 'check_sources': {}, 'wait_minutes': 15},
            'never_auto': ['.github/workflows/**'],
        })
        self.assertEqual(version.check(self.root), [])

    def test_the_block_is_not_part_of_the_config_document(self):
        """config() validates the block and leaves it out: its callers read one shape with or
        without the block, and merge_up() is the one reader of the block."""
        before = version.config(self.root)
        write_config(self.root, self.doc(merge_up_block(finish__strict=True)))
        self.assertEqual(version.config(self.root), before)
        self.assertNotIn('merge_up', before)
        self.assertIs(version.merge_up(self.root)['finish']['strict'], True)

    def test_defaults_are_copies(self):
        version.merge_up(self.root)['never_auto'].append('x')
        version.merge_up(self.root)['finish']['required_checks'].append('x')
        version.merge_up(self.root)['finish']['check_sources']['x'] = {'app': 'y'}
        self.assertEqual(version.MERGE_UP_DEFAULTS, {'finish': {'strict': False, 'required_checks': [], 'check_sources': {},
                                                                'wait_minutes': 15},
                                                     'never_auto': ['.github/workflows/**']})

    def test_a_complete_block_is_returned_as_written(self):
        block = merge_up_block(finish__strict=True, finish__required_checks=['pr-checks', 'other'],
                               finish__check_sources={'pr-checks': {'workflow': '.github/workflows/pr-checks.yml'},
                                                      'other': {'app': 'some-app'}})
        write_config(self.root, self.doc(block))
        self.assertEqual(version.merge_up(self.root), block)
        self.assertEqual(version.check(self.root), [])

    def test_a_partial_block_keeps_the_other_defaults(self):
        write_config(self.root, self.doc({'finish': {'strict': True}}))
        self.assertEqual(version.merge_up(self.root), {'finish': {'strict': True, 'required_checks': [], 'check_sources': {},
                                                                  'wait_minutes': 15},
                                                       'never_auto': ['.github/workflows/**']})
        write_config(self.root, self.doc({'never_auto': ['.github/workflows/**', '*sudoers*']}))
        self.assertEqual(version.merge_up(self.root), {'finish': {'strict': False, 'required_checks': [], 'check_sources': {},
                                                                  'wait_minutes': 15},
                                                       'never_auto': ['.github/workflows/**', '*sudoers*']})

    def test_unknown_top_level_key(self):
        self.refused(dict(DS_CONFIG, **{'merge-up': {}}), 'unknown key(s) merge-up', 'merge_up')

    def test_unknown_keys_inside_the_block(self):
        self.bad_block('unknown key(s) splice in "merge_up"', splice=True)
        self.bad_block('unknown key(s) stric in "merge_up.finish"', finish__stric=True)
        # the blocks only ds-tegra-distro has are unknown here
        self.bad_block('unknown key(s) lock_pin in "merge_up"', lock_pin={'verify_finish': False})
        self.bad_block('unknown key(s) meta_dsensos in "merge_up"', meta_dsensos={'never_auto': ['.github/workflows/**']})

    def test_objects_must_be_objects(self):
        self.refused(self.doc([]), '"merge_up" must be an object')
        self.refused(self.doc(None), '"merge_up" must be an object')
        self.bad_block('"merge_up.finish" must be an object', finish=True)

    def test_the_switch_must_be_a_json_boolean(self):
        for bad in ('true', 1, 0, None, 'false'):
            with self.subTest(bad=bad):
                self.bad_block('merge_up.finish.strict must be true or false', finish__strict=bad)

    def test_check_name_list(self):
        for bad in ('pr-checks', [''], [' pr-checks'], [1], {'pr-checks': True}, None):
            with self.subTest(bad=bad):
                self.bad_block('merge_up.finish.required_checks must be a list of non-empty strings',
                               finish__required_checks=bad)
        self.bad_block('merge_up.finish.required_checks has a duplicate', finish__required_checks=['a', 'a'])

    def test_check_sources(self):
        # ENG-2235 (2a review, trust should-fix 2): every required check names where it must come from
        wf = {'workflow': '.github/workflows/pr-checks.yml'}
        self.bad_block('merge_up.finish.check_sources has no source for the required check(s) a, b',
                       finish__required_checks=['a', 'b'], finish__check_sources={})
        self.bad_block('merge_up.finish.check_sources has no source for the required check(s) b',
                       finish__required_checks=['a', 'b'], finish__check_sources={'a': wf})
        self.bad_block('merge_up.finish.check_sources names c, which merge_up.finish.required_checks does not list',
                       finish__required_checks=['a'], finish__check_sources={'a': wf, 'c': wf})
        for bad in ([], 'pr-checks', None):
            self.bad_block('merge_up.finish.check_sources must be an object',
                           finish__required_checks=[], finish__check_sources=bad)
        for bad in ({}, {'workflow': '.github/workflows/pr-checks.yml', 'app': 'x'}, {'job': 'pr-checks'},
                    {'workflow': 'pr-checks.yml'}, {'workflow': '.github/workflows/sub/x.yml'},
                    {'workflow': '.github/workflows/x.yml@main'}, {'workflow': '.github/workflows/../x.yml'},
                    {'workflow': ['.github/workflows/x.yml']}, {'app': 'Ds-Bot'}, {'app': 'ds-bot[bot]'},
                    {'app': ''}, {'app': 1}, 'ds-bot', None):
            with self.subTest(bad=bad):
                self.bad_block('merge_up.finish.check_sources.a must be {"workflow": ".github/workflows/<file>.yml"} '
                               'or {"app": "<GitHub App slug>"}',
                               finish__required_checks=['a'], finish__check_sources={'a': bad})
        good = {'a': wf, 'b': {'app': 'some-app'}, 'c': {'workflow': '.github/workflows/x.yaml'}}
        write_config(self.root, self.doc(merge_up_block(finish__required_checks=['a', 'b', 'c'], finish__check_sources=good)))
        self.assertEqual(version.merge_up(self.root)['finish']['check_sources'], good)
        # without a required check, no source: the default
        write_config(self.root, self.doc({'finish': {'strict': True}}))
        self.assertEqual(version.merge_up(self.root)['finish']['check_sources'], {})
        # a list of required checks without its sources is refused, as an older config would have it
        self.refused(self.doc({'finish': {'required_checks': ['pr-checks']}}),
                     'merge_up.finish.check_sources has no source for the required check(s) pr-checks')

    def test_wait_minutes(self):
        # ENG-2235 (2c): a whole number of minutes the App token outlives (FINISH_WAIT_MAX, 50)
        self.assertEqual(version.FINISH_WAIT_MAX, 50)
        for bad in (0, 51, -1, 15.0, '15', True, None, [15]):
            with self.subTest(bad=bad):
                self.bad_block('merge_up.finish.wait_minutes must be a whole number of minutes from 1 to 50 '
                               '(the App token that merges after the wait lives 60 minutes)', finish__wait_minutes=bad)
        for good in (1, 15, 50):
            with self.subTest(good=good):
                write_config(self.root, self.doc(merge_up_block(finish__wait_minutes=good)))
                self.assertEqual(version.merge_up(self.root)['finish']['wait_minutes'], good)
                self.assertEqual(version.check(self.root), [])
        # absent: the default, 15
        write_config(self.root, self.doc(merge_up_block(finish__wait_minutes=DROP)))
        self.assertEqual(version.merge_up(self.root)['finish']['wait_minutes'], 15)

    def test_never_auto_list(self):
        self.bad_block('merge_up.never_auto must be a list of non-empty strings', never_auto='*sudoers*')
        self.bad_block('merge_up.never_auto has a duplicate', never_auto=['.github/workflows/**', '*.rules', '*.rules'])
        self.bad_block("merge_up.never_auto: glob 'a/**b': ** must be a whole path segment",
                       never_auto=['.github/workflows/**', 'a/**b'])
        # the list can grow and shrink, but never lose the workflow files
        self.bad_block('merge_up.never_auto must list .github/workflows/**', never_auto=[])
        self.bad_block('merge_up.never_auto must list .github/workflows/**', never_auto=['.github/workflows/*', '*sudoers*'])

    def test_the_shipped_config(self):
        """This checkout's release/config.json: the Part 1 shipped state (plan section 7), with
        rollout step 2's strict on (2026-11-24)."""
        mu = version.merge_up(version.SCRIPT_ROOT)
        # check_sources (ENG-2235): pr-checks only from this repo's PR checks workflow; wait_minutes
        # (ENG-2235, 2c): a bot finish waits at most 25 minutes for it (pr-checks.yml's job times out at
        # 20; 3 of 40 sensor-portal pr-checks runs took over 15 minutes, the longest 19.9)
        self.assertEqual(mu, {'finish': {'strict': True, 'required_checks': ['pr-checks'],
                                         'check_sources': {'pr-checks': {'workflow': '.github/workflows/pr-checks.yml'}},
                                         'wait_minutes': 25},
                              'never_auto': ['.github/workflows/**', '*sudoers*']})
        self.assertIs(mu['finish']['strict'], True)
        with open(os.path.join(version.SCRIPT_ROOT, 'release/config.json')) as f:
            raw = json.load(f)['merge_up']
        self.assertEqual(raw, mu, 'the shipped block spells out every key (no reliance on a default)')

    def test_config_cli(self):
        write_config(self.root, self.doc(merge_up_block()))

        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = version.main(['--root', self.root, 'config', *args])
            return rc, out.getvalue(), err.getvalue()

        rc, out, _ = run()
        self.assertEqual((rc, json.loads(out)), (0, DS_CONFIG))
        rc, out, _ = run('--key', 'merge_up')
        self.assertEqual((rc, json.loads(out)), (0, merge_up_block()))
        self.assertEqual(run('--key', 'merge_up.finish.strict')[:2], (0, 'false\n'))
        self.assertEqual(run('--key', 'merge_up.finish.required_checks')[:2], (0, '["pr-checks"]\n'))
        self.assertEqual(run('--key', 'merge_up.never_auto')[:2], (0, '[".github/workflows/**", "*sudoers*"]\n'))
        self.assertEqual(run('--key', 'product_prefix')[:2], (0, 'false\n'))
        rc, _, err = run('--key', 'merge_up.finish.nope')
        self.assertEqual(rc, 1)
        self.assertIn("no key 'merge_up.finish.nope'", err)
        write_config(self.root, self.doc({'finish': {'strict': 'yes'}}))
        for args in (('--key', 'merge_up.finish.strict'), ('--key', 'product_prefix'), ()):
            rc, out, err = run(*args)
            self.assertEqual((rc, out), (1, ''))
            self.assertIn('merge_up.finish.strict must be true or false', err)
        # a key that is neither a top-level key nor a path into the block is a usage error, as before
        write_config(self.root, self.doc(merge_up_block()))
        r = subprocess.run([sys.executable, version.__file__, '--root', self.root, 'config', '--key', 'nope'],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn('invalid choice', r.stderr)


class NeverAutoRegexTests(unittest.TestCase):
    """version.never_auto_regex: the never_auto match, wider than glob_regex."""

    def match(self, pattern, path):
        return version.never_auto_regex(pattern).fullmatch(path) is not None

    def test_a_pattern_without_a_slash_matches_any_one_segment(self):
        for path in ('sudoers', 'a/b/50-ds-sudoers', 'etc/sudoers.d/ds-portal', 'packaging/sudoers/portal', 'x/sudoers.d/a/b'):
            self.assertTrue(self.match('*sudoers*', path), path)
        self.assertFalse(self.match('*sudoers*', 'etc/sudo/ers'))
        self.assertFalse(self.match('sudoers', 'etc/sudoers.d/x'))
        self.assertTrue(self.match('sudoers', 'etc/sudoers/x'))
        self.assertTrue(self.match('?.rules', 'a/b.rules/c'))
        self.assertFalse(self.match('?.rules', 'a/bb.rules/c'))

    def test_case_does_not_count(self):
        self.assertTrue(self.match('*sudoers*', 'debian/ds-portal.SUDOERS'))
        self.assertTrue(self.match('*SUDOERS*', 'etc/sudoers.d/x'))
        self.assertTrue(self.match('.github/workflows/**', '.GitHub/WORKFLOWS/a.yml'))
        self.assertTrue(self.match('a/**/b', 'A/x/B'))

    def test_a_pattern_with_a_slash_keeps_its_meaning(self):
        self.assertTrue(self.match('a/**', 'a/x/y'))
        self.assertFalse(self.match('a/**', 'a'))
        self.assertFalse(self.match('a/**', 'x/a/b'))
        self.assertFalse(self.match('a/*.sh', 'a/b/c.sh'))
        self.assertFalse(self.match('a/b', 'a/b/c'))

    def test_a_newline_in_a_file_name_does_not_get_a_path_past_the_list(self):
        # git allows the name, and the conflicted paths are read NUL-separated
        self.assertTrue(self.match('.github/workflows/**', '.github/workflows/a\nb.yml'))
        self.assertTrue(self.match('.github/workflows/**', '.github/workflows/x/a\nb/c.yml'))
        self.assertTrue(self.match('a/**/b', 'a/x\ny/b'))
        self.assertTrue(self.match('*sudoers*', 'etc/sudoers.d/a\nb'))
        self.assertTrue(self.match('*sudoers*', 'a\nb/ds.sudoers'))
        self.assertTrue(self.match('a/?.sh', 'a/\n.sh'))
        self.assertFalse(self.match('.github/workflows/**', '.github/workflows\n/a.yml'))
        self.assertFalse(self.match('a/**', 'x\na/b'))

    def test_it_never_matches_less_than_glob_regex(self):
        paths = ['a', 'a/b', 'a/b/c.sh', 'x/keys.sh', 'x/my_keys_2.sh', 'sudoers', 'a/b/50-ds-sudoers', '.github/workflows/x.yml', 'kas/include/security/a/b']
        for pattern in ('*sudoers*', '*keys*.sh', '.github/workflows/**', 'kas/include/security/**', 'a/*', 'a/**/c.sh', '?'):
            for path in paths:
                if version.glob_regex(pattern).fullmatch(path):
                    self.assertTrue(self.match(pattern, path), (pattern, path))

    def test_glob_regex_itself_is_unchanged(self):
        glob = lambda pattern, path: version.glob_regex(pattern).fullmatch(path) is not None
        self.assertFalse(glob('*sudoers*', 'etc/sudoers.d/ds-portal'))
        self.assertFalse(glob('*sudoers*', 'debian/ds-portal.SUDOERS'))
        self.assertFalse(glob('.github/workflows/**', '.GitHub/workflows/a.yml'))

    def test_it_refuses_what_glob_regex_refuses(self):
        for bad in ('a/**b', '[a]', '**', '/a', 'a//b', '!a'):
            with self.assertRaises(version.CheckError, msg=bad):
                version.never_auto_regex(bad)


class GlobTests(unittest.TestCase):
    """version.glob_regex: the one implementation of the never_auto glob semantics."""

    def matches(self, pattern, path):
        return version.glob_regex(pattern).fullmatch(path) is not None

    def test_table(self):
        cases = [
            # ** as the last segment: everything beneath, at any depth, not the directory itself
            ('.github/workflows/**', '.github/workflows/build.yml', True),
            ('.github/workflows/**', '.github/workflows/sub/dir/x.yml', True),
            ('.github/workflows/**', '.github/workflows', False),
            ('.github/workflows/**', '.github/workflowsx/build.yml', False),
            ('.github/workflows/**', 'x/.github/workflows/build.yml', False),
            ('.github/workflows/**', '.github/dependabot.yml', False),
            # a pattern with a slash is anchored at the repo root
            ('scripts-secboot/**', 'scripts-secboot/burn_fuses.sh', True),
            ('scripts-secboot/**', 'tools/scripts-secboot/burn_fuses.sh', False),
            # ** in front and in the middle: zero or more directories
            ('**/files/*.rules', 'files/a.rules', True),
            ('**/files/*.rules', 'recipes/x/files/a.rules', True),
            ('**/files/*.rules', 'recipes/x/files/sub/a.rules', False),
            ('a/**/b.txt', 'a/b.txt', True),
            ('a/**/b.txt', 'a/x/b.txt', True),
            ('a/**/b.txt', 'a/x/y/z/b.txt', True),
            ('a/**/b.txt', 'a/xb.txt', False),
            ('a/**/b.txt', 'za/x/b.txt', False),
            # * and ? stay inside one path segment
            ('a/*/b.txt', 'a/x/b.txt', True),
            ('a/*/b.txt', 'a/x/y/b.txt', False),
            ('a/*/b.txt', 'a/b.txt', False),
            ('kas/*.yml', 'kas/local.yml', True),
            ('kas/*.yml', 'kas/include/base.yml', False),
            ('a/?.txt', 'a/b.txt', True),
            ('a/?.txt', 'a/bc.txt', False),
            ('a/?.txt', 'a//.txt', False),
            # no slash: the file name alone, at any depth
            ('*sudoers*', 'sudoers', True),
            ('*sudoers*', 'recipes-core/x/files/50-ds-sudoers', True),
            ('*sudoers*', 'recipes-core/x/files/sudoers.d.conf', True),
            ('*sudoers*', 'recipes-core/ds-sudoers/files/rules.conf', False),  # the name, not a directory
            ('*keys*.sh', 'scripts-luks/fetch_luks_keys.sh', True),
            ('*keys*.sh', 'gen_uefi_keys_dts.sh', True),
            ('*keys*.sh', 'scripts/keys.sh.orig', False),
            ('*keys*.sh', 'keys/run.sh', False),
            ('*.rules', 'recipes/udev/files/99-ds.rules', True),
            ('*.rules', 'recipes/udev/files/99-ds.rules.in', False),
            ('Makefile', 'Makefile', True),
            ('Makefile', 'sub/Makefile', True),
            ('Makefile', 'sub/makefile', False),  # case-sensitive
            ('Makefile', 'sub/Makefile.am', False),
            # everything but * ? ** is literal
            ('a.b/c+d/(e)/**', 'a.b/c+d/(e)/f', True),
            ('a.b/c+d/(e)/**', 'axb/c+d/(e)/f', False),
            ('a.b/c+d/(e)/**', 'a.b/ccd/(e)/f', False),
            ('*.y?l', 'x/a.yml', True),
            ('*.y?l', 'x/a.yl', False),
            ('*.y?l', 'x/a$yml', False),
        ]
        for pattern, path, want in cases:
            with self.subTest(pattern=pattern, path=path):
                self.assertEqual(self.matches(pattern, path), want)

    def test_refused_patterns(self):
        for bad in ('', None, 5, ['a'], '/a', 'a/', 'a//b', './a', 'a/../b', 'a/**b', '**a/b', 'a**',
                    '*', '**', '*/**', '**/*', '[ab].sh', 'a/{b,c}', 'a\\b', '!a', ' a', 'a '):
            with self.subTest(bad=bad):
                with self.assertRaises(version.CheckError):
                    version.glob_regex(bad)


if __name__ == '__main__':
    unittest.main()

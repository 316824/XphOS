"""Install a stable SDK toolchain before allowing Buildozer to skip updates.

Buildozer 1.6 lists preview Build Tools, then installs the normalized version
from the stable channel. Pin and validate the actual installed tools instead.
"""
import argparse
import configparser
from pathlib import Path
import re
import subprocess


def _version(value):
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value):
        raise ValueError('Android Build Tools must be an explicit stable x.y.z version')
    return tuple(int(part) for part in value.split('.'))


def _set_skip_update(text):
    section = re.search(r'(?m)^\[app\][ \t]*$', text)
    if section is None:
        raise ValueError('[app] section missing from buildozer.spec')
    following = re.search(r'(?m)^\[', text[section.end():])
    stop = section.end()+following.start() if following else len(text)
    app = text[section.end():stop]
    pattern = re.compile(r'(?m)^android\.skip_update[ \t]*=.*$')
    line = 'android.skip_update = True'
    app = pattern.sub(line, app) if pattern.search(app) else app.rstrip()+'\n'+line+'\n'
    return text[:section.end()]+app+text[stop:]


def _require_tool(directory, name, alternatives=()):
    if not any((directory/candidate).is_file() for candidate in (name, *alternatives)):
        raise ValueError(f'Android SDK is missing {name} in {directory}')


def prepare(spec, build_tools, *, run=None):
    run = subprocess.run if run is None else run
    wanted = _version(build_tools)
    spec = Path(spec).resolve()
    original = spec.read_text(encoding='utf-8')
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(original)
    if not config.has_section('app'):
        raise ValueError('[app] section missing from buildozer.spec')
    app = config['app']
    sdk_value = app.get('android.sdk_path', '').strip()
    target = app.get('android.api', '').strip()
    if not sdk_value or not re.fullmatch(r'[1-9][0-9]*', target):
        raise ValueError('Qt must provide android.sdk_path and a numeric android.api')
    sdk_value = sdk_value.replace('%(source.dir)s', str(spec.parent))
    sdk = Path(sdk_value).expanduser()
    if not sdk.is_absolute():
        sdk = spec.parent/sdk
    sdk = sdk.resolve()
    manager = next((candidate for candidate in (
        sdk/'tools/bin/sdkmanager', sdk/'cmdline-tools/latest/bin/sdkmanager',
        sdk/'tools/bin/sdkmanager.bat', sdk/'cmdline-tools/latest/bin/sdkmanager.bat')
        if candidate.is_file()), None)
    if manager is None:
        raise ValueError('Qt SDK download did not provide sdkmanager')
    # Never use --update or a preview channel: the exact spelling remains intact.
    run([str(manager), f'--sdk_root={sdk}', '--channel=0', '--install',
         'platform-tools', f'build-tools;{build_tools}', f'platforms;android-{target}'],
        input='y\n'*64, text=True, check=True)
    tools = sdk/'build-tools'/build_tools
    _require_tool(tools, 'aidl', ('aidl.exe',))
    _require_tool(tools, 'aapt2', ('aapt2.exe',))
    _require_tool(tools, 'apksigner', ('apksigner.bat',))
    _require_tool(sdk/'platform-tools', 'adb', ('adb.exe',))
    _require_tool(sdk/'platforms'/f'android-{target}', 'android.jar')
    # Buildozer/P4A choose the highest installed directory. Refuse an unexpected
    # newer or preview toolchain rather than claim the requested pin is in use.
    for installed in (sdk/'build-tools').iterdir():
        if installed.is_dir() and _version(installed.name) > wanted:
            raise ValueError(f'Unexpected newer Android Build Tools: {installed.name}')
    # Only skip Buildozer's automatic package updates after the SDK is complete.
    spec.write_text(_set_skip_update(original), encoding='utf-8')
    return sdk, target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec', type=Path, default=Path('buildozer.spec'))
    parser.add_argument('--build-tools', required=True)
    args = parser.parse_args()
    try:
        sdk, target = prepare(args.spec, args.build_tools)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Android SDK preparation failed: {error}\n')
    print(f'Verified stable Android Build Tools {args.build_tools}; target API {target}; SDK {sdk}')


if __name__ == '__main__':
    main()

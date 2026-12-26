import codecs
from os import path
from re import M, search

from setuptools import setup

with open("README.md", "r") as fh:
    long_description = fh.read()

here = path.abspath(path.dirname(__file__))


def read(*parts):
    with codecs.open(path.join(here, *parts), "r") as fp:
        return fp.read()


def find_version(*file_paths):
    version_file = read(*file_paths)
    version_match = search(r"^__version__ = ['\"]([^'\"]*)['\"]", version_file, M)
    if version_match:
        return version_match.group(1)
    raise RuntimeError("Unable to find version string.")


dynamic_version = find_version("hints", "__init__.py")

s = setup(
    name="hints",
    version=dynamic_version,
    author="Alfredo Sequeida",
    description="Hints lets you navigate GUI applications in Linux without your"
    ' mouse by displaying "hints" you can type on your keyboard to interact'
    " with GUI elements.",
    long_description=long_description,
    long_description_content_type="text/markdown",
    url="https://github.com/AlfredoSequeida/hints",
    download_url="https://github.com/AlfredoSequeida/hints/archive/"
    + dynamic_version
    + ".tar.gz",
    keywords=[
        "vim",
        "vimium",
        "hints",
        "mouseless",
        "keyboard",
        "keyboard navigation",
        "linux",
        "x11",
        "wayland",
    ],
    python_requires=">=3.14",
    platforms=["Linux"],
    classifiers=[
        "Intended Audience :: End Users/Desktop",
        "Topic :: Desktop Environment",
        "Topic :: Desktop Environment :: Window Managers",
        "License :: OSI Approved :: GNU General Public License v3 (GPLv3)",
        "Operating System :: POSIX :: Linux",
        "Programming Language :: Python",
    ],
    license="GPLv3",
    packages=["hints", "hints.backends", "hints.huds", "hints.window_systems"],
    include_package_data=True,
    install_requires=[
        # Newer versions need a newer GLib than Ubuntu 24.04 has.
        "PyGObject==3.50.0",
        "pillow",
        "pyscreenshot",
        "opencv-python",
        "evdev",
        "dbus-python",
        "rich",
    ],
    extras_require={"test": ["pytest"]},
    entry_points={
        "console_scripts": [
            "hints = hints.cli:main",
            "hintsd = hints.service:main",
        ]
    },
)

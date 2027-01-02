# Third-Party Notices

Agent release distributions and the standalone Windows installer redistribute
the following packages under `desktop_agent/libs` for the documented CPython
3.8 Windows runtime. A bare source checkout that does not contain `cv2` relies
on the distributor or user to supply the compatible OpenCV wheel. The package
metadata and full license files remain in each distribution directory.

| Package | Version | License | License file |
|---|---:|---|---|
| NumPy | 1.24.4 | BSD-3-Clause | `desktop_agent/libs/numpy-1.24.4.dist-info/LICENSE.txt` |
| Pillow | 10.4.0 | HPND | `desktop_agent/libs/pillow-10.4.0.dist-info/LICENSE` |
| comtypes | 1.4.12 | MIT | `desktop_agent/libs/comtypes-1.4.12.dist-info/licenses/LICENSE.txt` |
| bettercam | 1.0.0 | MIT | `desktop_agent/libs/bettercam-1.0.0.dist-info/LICENSE` |
| OpenCV (opencv-python-headless) | 4.11.0.86 | Apache-2.0 | `desktop_agent/libs/opencv_python_headless-4.11.0.86.dist-info/LICENSE.txt` |
| OpenCV Python packaging | 4.11.0.86 | MIT | `desktop_agent/libs/opencv_python_headless-4.11.0.86.dist-info/LICENSE-3RD-PARTY.txt` |

NumPy additionally bundles third-party components described in
`desktop_agent/libs/numpy-1.24.4.dist-info/LICENSES_bundled.txt` and the
license files retained in the package tree.

OpenCV is bundled in `desktop_agent/libs/cv2` and used by the BetterCam capture
path. Its Apache-2.0 license, the opencv-python packaging license, and the
third-party component notices shipped with the wheel are retained in the
`opencv_python_headless-4.11.0.86.dist-info` and `cv2` directories.

AI Desktop Agent itself is licensed under GPL-3.0-only; see the root
`LICENSE`. The bundled components remain under their respective licenses, and
the project license does not replace or override those terms.

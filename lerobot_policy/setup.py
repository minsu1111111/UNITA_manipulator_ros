import os
from glob import glob

from setuptools import find_packages, setup

package_name = "lerobot_policy"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages", [f"resource/{package_name}"]),
        (f"share/{package_name}", ["package.xml"]),
        # 정책 호스트는 lerobot env(py3.12)에서 돈다. ROS 쪽 python 으로는 import 하지 않으므로 데이터 파일로 설치
        (os.path.join("share", package_name, "hosts"), glob("hosts/*.py")),
    ],
    install_requires=["setuptools", "pyzmq"],
    zip_safe=True,
    maintainer="UNITA Manipulation",
    maintainer_email="kms62197724@gmail.com",
    description="학습한 정책(SmolVLA, ACT …)으로 로봇을 움직이는 policy 노드",
    license="Apache-2.0",
    tests_require=["pytest"],
    entry_points={
        "console_scripts": [
            "policy = lerobot_policy.policy_node:main",
        ],
    },
)

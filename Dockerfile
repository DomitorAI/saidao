# SPDX-License-Identifier: GPL-3.0-or-later
# ros:jazzy of December 2026 (a list for amd64 and arm64; saidao is tested on amd64 only).
FROM ros:jazzy@sha256:c7f97b40c5f31c00622bad14535a1fda6cc4d650f3c4c1b21e898cb68e68f75c

# The package mirrors are sometimes caught in the middle of an update: try again.
RUN for try in 1 2 3 4 5; do apt-get -o Acquire::Retries=3 update && break; sleep 30; false; done \
 && apt-get install -y --no-install-recommends python3-pytest ros-jazzy-rmw-cyclonedds-cpp \
 && rm -rf /var/lib/apt/lists/*

# The public Hospital Controller (GPL-3.0-or-later), fixed at the tested version.
RUN git clone -q https://github.com/Siemens-Healthineers/HOSPITAL-CONTROLLER /opt/hospital \
 && git -C /opt/hospital checkout -q bf678d59c9f751d96ca5b5a5eb53ac05a79af8ac \
 && . /opt/ros/jazzy/setup.sh \
 && mkdir /opt/ws && cd /opt/ws \
 && colcon build --base-paths /opt/hospital/src \
      --packages-up-to hospital_controller hospital_robot \
      --cmake-args -DBUILD_TESTING=OFF \
 && rm -rf build log /opt/hospital/.git

# UDP works between containers and the host alike; shared memory does not.
ENV PARAMS=/opt/hospital/src/hospital_bringup/config/hospital_params.yaml \
    HOSPITAL_COMMIT=bf678d59c9f751d96ca5b5a5eb53ac05a79af8ac \
    PYTHONPATH=/bench/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST FASTDDS_BUILTIN_TRANSPORTS=UDPv4 \
    HOME=/tmp ROS_LOG_DIR=/tmp/ros
WORKDIR /bench
COPY LICENSE NOTICE ./
COPY src src
COPY scenarios scenarios
ENTRYPOINT ["bash", "/bench/src/tools/docker_entry.sh"]
CMD ["--help"]

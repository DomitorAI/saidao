# SPDX-License-Identifier: GPL-3.0-or-later
"""Controllers plus the demo robot, without RViz.

    ros2 launch src/launch/demo.launch.py params_file:=<...>/hospital_params.yaml
"""
import yaml
from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, GroupAction, IncludeLaunchDescription,
                            OpaqueFunction)
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import ComposableNodeContainer, SetRemap
from launch_ros.descriptions import ComposableNode
from launch_ros.substitutions import FindPackageShare


def _robot(context):
    robots = LaunchConfiguration("robots").perform(context)
    if robots == "none":
        return []
    with open(LaunchConfiguration("params_file").perform(context), encoding="utf-8") as f:
        params = yaml.safe_load(f)["robot_server_node"]["ros__parameters"]
    params.pop("robot_ids", None)
    return [ComposableNodeContainer(
        name="hospital_robots_container", namespace="", output="screen",
        package="rclcpp_components", executable="component_container",
        composable_node_descriptions=[ComposableNode(
            package="hospital_robot", plugin="hospital_robot::RobotServerNode",
            name=f"{robot}_server", parameters=[{**params, "robot_id": robot}])
            for robot in robots.split(",")])]


# Names that a proxy takes over when it is used.
PROXIES = {"door_proxy": ("doors/operate", "doors/state", "doors/states", "doors/get_states"),
           "scan_proxy": ("ct/scan/run",), "table_proxy": ("ct/table/move",)}


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("params_file"),
        DeclareLaunchArgument("robots", default_value="robot_1",
                              description="demo robots, comma-separated, or none"),
        *(DeclareLaunchArgument(proxy, default_value="false") for proxy in PROXIES),
        GroupAction([
            *(SetRemap(f"/hospital/{name}", f"/saidao/{name}",
                       condition=IfCondition(LaunchConfiguration(proxy)))
              for proxy, names in PROXIES.items() for name in names),
            IncludeLaunchDescription(
                PathJoinSubstitution([FindPackageShare("hospital_controller"),
                                      "launch", "controller.launch.py"]),
                launch_arguments={"params_file": LaunchConfiguration("params_file")}.items())]),
        OpaqueFunction(function=_robot)])

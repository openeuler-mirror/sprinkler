#!/usr/bin/env python3

from sprinkler.arguments import parse_args
from sprinkler.plog.plog import plog_exec
from sprinkler.auto.auto import auto_exec
from sprinkler.config.config import config_exec
from sprinkler.connect.connect import connect_exec
from sprinkler.network.network import network_exec
from sprinkler.auto.bandwidth.hixl import hixl_exec
from sprinkler.utils.utils import _RUN_PATH


def main(args=None):
    print('Sprinkler Path is {}'.format(_RUN_PATH))
    args = parse_args(args)
    plog_exec()
    auto_rc = auto_exec()
    config_exec()
    connect_exec()
    network_exec()
    hixl_exec()
    if (args.cpu_perf_query or args.npu_bin_check or args.cluster_nopass
            or args.npu_set_device or args.ping_check or args.flops
            or args.pta_test or args.rootinfo):
        return auto_rc


if __name__ == "__main__":
    import sys
    sys.exit(main())

from sprinkler.arguments import get_args


def network_exec(args=None):
    from .execute_npu import execute_npu_request
    args = args or get_args()
    if args.execute_npu is not None:
        execute_npu_request(args)

from sprinkler.arguments import get_args


def network_exec():
    from .execute_npu import execute_npu
    args = get_args()
    if args.execute_npu is not None:
        execute_npu()

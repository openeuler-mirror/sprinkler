import argparse
import os

import torch
import torch_npu

local_rank = int(os.getenv('LOCAL_RANK'))
parser = argparse.ArgumentParser()
parser.add_argument('--rank', type=str, default=None)
args, _ = parser.parse_known_args()
device = local_rank
if args.rank:
    device = [int(r) for r in args.rank.split(',')][local_rank]
torch.npu.set_device(device)
print(device)
# Call the hccl init process
torch.distributed.init_process_group(backend='hccl', init_method='env://')

a = torch.ones(1).npu()
print(device)

torch.distributed.all_reduce(a)
print('Hccl: ', a.cpu(), device)

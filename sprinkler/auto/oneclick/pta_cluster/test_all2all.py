import argparse
import os

import torch
import torch_npu
import torch.distributed as dist

local_rank = int(os.environ['LOCAL_RANK'])
global_rank = int(os.environ['RANK'])
parser = argparse.ArgumentParser()
parser.add_argument('--rank', type=str, default=None)
args, _ = parser.parse_known_args()
device_id = local_rank
if args.rank:
    device_id = [int(r) for r in args.rank.split(',')][local_rank]
torch.npu.set_device(device_id)
device = f"npu:{device_id}"
print(f"==============={device}==============set device done")

dist.init_process_group(backend='hccl', init_method='env://')
world_size = dist.get_world_size()

input_tensor = torch.tensor([global_rank for _ in range(world_size)]).npu().bfloat16()
output_tensor_list = torch.empty([world_size]).npu().bfloat16()
dist.all_to_all_single(output_tensor_list, input_tensor)
print(output_tensor_list)

dist.destroy_process_group()

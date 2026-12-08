"""Hardware profiles and workloads, with the source of every number.

Throughput is in OUTPUT (generated) tokens per second per unit, because token
generation is what limits serving capacity. It depends on the model being
served, so each profile carries one figure per workload; `None` means no
published figure exists and that hardware/workload pairing is not offered.

Sources
  [SPOD]   NVIDIA DGX SuperPOD Data Center Design (DGX H100), DG-11301-001 v4, Table 1.
  [BW]     NVIDIA Blackwell Datasheet 4204213 (Oct 2025): GPT-MoE-1.8T real-time
           output tok/s per GPU (TTL 50 ms, FTL 5 s, 32,768 in / 1,024 out):
           HGX H100 3.5, GB200 NVL72 116, HGX B200 58. "Projected performance".
  [MLPERF] NVIDIA, "Blackwell Platform Sets New LLM Inference Records in MLPerf
           Inference v4.1" (Aug 2024), Table 1: Llama 2 70B Server, 1x B200 =
           10,756 tok/s = 4x H100 per GPU -> H100 ~2,690 tok/s/GPU. Latency limits
           (MLCommons rules, conversational): TTFT 2 s, TPOT 200 ms. Llama 2 70B is
           the GPT-3.5 proxy (Llama 2 paper, Table 4: MMLU 68.9 vs 70.0, GSM8K 56.8 vs 57.1).
  [ESTIMATED] Derived from the sources above, not measured: GB200 NVL72 on the
           GPT-3.5 proxy = MLPerf B200 Llama 2 70B (10,756 tok/s/GPU) x the NVL72/B200
           per-GPU ratio on GPT-MoE-1.8T from [BW] (116 / 58 = 2x) x 72 GPUs.
  [ASSUMED] Not in any provided source; operator-editable assumption.
"""

from typing import Dict, List, Optional, TypedDict


class HardwareProfile(TypedDict):
    id: str
    name: str
    unit: str  # "node" | "rack"
    gpus_per_unit: int
    active_kw: float
    idle_kw: float
    off_kw: float
    throughput: Dict[str, Optional[float]]  # workload id -> output tok/s per unit
    sources: Dict[str, str]  # field -> source tag / note
    assumed: List[str]  # fields that are assumptions
    estimated: List[str]  # fields derived from sources rather than published directly


class Workload(TypedDict):
    id: str
    label: str
    model_filter: str  # value of the "Model" column in Neon
    default_units: Dict[str, int]  # hardware id -> fleet size putting the peak at ~70% of the fleet
    default_demand_scale: float
    color_slot: int


HARDWARE_PROFILES: Dict[str, HardwareProfile] = {
    "dgx_h100": {
        "id": "dgx_h100",
        "name": "NVIDIA DGX H100 (8x H100)",
        "unit": "node",
        "gpus_per_unit": 8,
        "active_kw": 10.2,
        "idle_kw": 2.5,
        "off_kw": 0.1,
        "throughput": {"gpt35": 21_500, "gpt4": 28},
        "sources": {
            "active_kw": "[SPOD] Table 1: system power 10.2 kW max",
            "throughput.gpt35": "[MLPERF] Llama 2 70B Server ~2,690 tok/s/GPU x 8",
            "throughput.gpt4": "[BW] GPT-MoE-1.8T 3.5 tok/s/GPU x 8",
            "idle_kw": "[ASSUMED] ~25% of max",
            "off_kw": "[ASSUMED] BMC/standby",
        },
        "assumed": ["idle_kw", "off_kw"],
        "estimated": [],
    },
    "gb200_nvl72": {
        "id": "gb200_nvl72",
        "name": "NVIDIA GB200 NVL72 (72x B200, 36x Grace)",
        "unit": "rack",
        "gpus_per_unit": 72,
        "active_kw": 120.0,
        "idle_kw": 15.0,
        "off_kw": 1.0,
        "throughput": {"gpt35": 1_548_864, "gpt4": 8_352},
        "sources": {
            "throughput.gpt35": "[ESTIMATED] MLPerf B200 Llama 2 70B 10,756 tok/s/GPU x 2 (NVL72 vs B200 per GPU, [BW] 116/58) x 72",
            "throughput.gpt4": "[BW] GPT-MoE-1.8T 116 tok/s/GPU x 72",
            "active_kw": "[ASSUMED] team notebook value; datasheet gives only GPU TDP up to 1.2 kW (86.4 kW for 72 GPUs)",
            "idle_kw": "[ASSUMED] team notebook value",
            "off_kw": "[ASSUMED] pumps/BMC standby",
        },
        "assumed": ["active_kw", "idle_kw", "off_kw"],
        "estimated": ["throughput.gpt35"],
    },
    "dgx_b200": {
        "id": "dgx_b200",
        "name": "NVIDIA DGX B200 (8x B200)",
        "unit": "node",
        "gpus_per_unit": 8,
        "active_kw": 14.3,
        "idle_kw": 3.4,
        "off_kw": 0.15,
        "throughput": {"gpt35": 86_048, "gpt4": 464},
        "sources": {
            "throughput.gpt35": "[MLPERF] Llama 2 70B Server 10,756 tok/s/GPU x 8",
            "throughput.gpt4": "[BW] GPT-MoE-1.8T 58 tok/s/GPU x 8",
            "active_kw": "[ASSUMED] datasheet gives only GPU TDP up to 1 kW (8 kW for 8 GPUs)",
            "idle_kw": "[ASSUMED]",
            "off_kw": "[ASSUMED]",
        },
        "assumed": ["active_kw", "idle_kw", "off_kw"],
        "estimated": [],
    },
}

WORKLOADS: Dict[str, Workload] = {
    "gpt35": {
        "id": "gpt35",
        "label": "GPT-3.5",
        "model_filter": "ChatGPT",
        "default_units": {"dgx_h100": 10_000, "dgx_b200": 2_500, "gb200_nvl72": 140},
        "default_demand_scale": 6_000_000,
        "color_slot": 3,
    },
    "gpt4": {
        "id": "gpt4",
        "label": "GPT-4",
        "model_filter": "GPT-4",
        "default_units": {"dgx_h100": 240_000, "dgx_b200": 14_500, "gb200_nvl72": 800},
        "default_demand_scale": 150_000,
        "color_slot": 7,
    },
}


# The dashboard models one datacenter running one hardware type site-wide,
# serving one model stream at a time.
DEFAULT_WORKLOAD = "gpt4"
DEFAULT_HARDWARE = "gb200_nvl72"


def throughput(hw_id: str, workload: str) -> Optional[float]:
    return HARDWARE_PROFILES[hw_id]["throughput"].get(workload)

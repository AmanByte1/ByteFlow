"""
LocalAI Accelerator - Optimize local AI model inference with intelligent CPU/GPU management

Core Features:
    - System profiling (CPU/GPU detection)
    - Resource monitoring (real-time tracking)
    - Model management (load/unload)
    - Request optimization (queuing & prioritization)
    - Paged attention (vLLM-inspired)
    - Continuous batching (efficient request handling)
    - Multi-GPU support (tensor & pipeline parallelism)
    - Kernel fusion (CUDA optimization)

Usage:
    # Basic
    from local_ai_accelerator import LocalAIAccelerator
    accelerator = LocalAIAccelerator()
    response = accelerator.inference("What is AI?", "phi-2")
    
    # Advanced (with all optimizations)
    from local_ai_accelerator import AdvancedLocalAIAccelerator
    accelerator = AdvancedLocalAIAccelerator(num_gpus=2)
    response = accelerator.advanced_inference("Your prompt", "phi-2")
"""

__version__ = "2.0.0"
__author__ = "LocalAI Community"

from .ollama_backend import OllamaBackend, BackendError

# Legacy research modules are optional and loaded only when requested.
from importlib import import_module
_EXPORT_MODULES = {'SystemProfiler': 'system_profiler', 'ModelManager': 'model_manager', 'ResourceMonitor': 'resource_monitor', 'RequestOptimizer': 'request_optimizer', 'LocalAIAccelerator': 'accelerator', 'PagedAttentionConfig': 'paged_attention', 'PagedAttentionOptimizer': 'paged_attention', 'PagedAttentionScheduler': 'paged_attention', 'BatchConfig': 'continuous_batching', 'ContinuousBatcher': 'continuous_batching', 'DynamicBatchingScheduler': 'continuous_batching', 'TokenBasedScheduler': 'continuous_batching', 'GPUDetector': 'multi_gpu_support', 'TensorParallelism': 'multi_gpu_support', 'PipelineParallelism': 'multi_gpu_support', 'HybridParallelism': 'multi_gpu_support', 'DistributedInferenceEngine': 'multi_gpu_support', 'ParallelismType': 'multi_gpu_support', 'KernelOptimizer': 'kernel_optimization', 'AttentionOptimizer': 'kernel_optimization', 'KernelFusionEngine': 'kernel_optimization', 'OptimizationProfile': 'kernel_optimization', 'AdvancedLocalAIAccelerator': 'advanced_accelerator', 'FrameworkBridge': 'framework_bridges', 'FrameworkType': 'framework_bridges', 'FrameworkConfig': 'framework_bridges', 'vLLMBridge': 'framework_bridges', 'SGLangBridge': 'framework_bridges', 'TensorRTLLMBridge': 'framework_bridges', 'FrameworkBridgeFactory': 'framework_bridges', 'FrameworkComparator': 'framework_bridges', 'AcceleratedByteFlowInference': 'byteflow_integration', 'ByteFlowAcceleratorPipeline': 'byteflow_integration', 'ByteFlowConfig': 'byteflow_integration'}

def __getattr__(name):
    if name in _EXPORT_MODULES:
        value = getattr(import_module("." + _EXPORT_MODULES[name], __name__), name)
        globals()[name] = value
        return value
    raise AttributeError(name)

__all__ = [
    "OllamaBackend", "BackendError",
    # Core
    "SystemProfiler",
    "ModelManager",
    "ResourceMonitor",
    "RequestOptimizer",
    "LocalAIAccelerator",
    # Advanced
    "PagedAttentionConfig",
    "PagedAttentionOptimizer",
    "PagedAttentionScheduler",
    "BatchConfig",
    "ContinuousBatcher",
    "DynamicBatchingScheduler",
    "TokenBasedScheduler",
    "GPUDetector",
    "TensorParallelism",
    "PipelineParallelism",
    "HybridParallelism",
    "DistributedInferenceEngine",
    "ParallelismType",
    "KernelOptimizer",
    "AttentionOptimizer",
    "KernelFusionEngine",
    "OptimizationProfile",
    "AdvancedLocalAIAccelerator",
    # Framework Bridges
    "FrameworkBridge",
    "FrameworkType",
    "FrameworkConfig",
    "vLLMBridge",
    "SGLangBridge",
    "TensorRTLLMBridge",
    "FrameworkBridgeFactory",
    "FrameworkComparator",
    # ByteFlow Integration
    "AcceleratedByteFlowInference",
    "ByteFlowAcceleratorPipeline",
    "ByteFlowConfig",
]

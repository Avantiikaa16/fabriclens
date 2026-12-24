# AI and HPC networking: what is tested and what is only documented

| Topic | Status here |
|---|---|
| Distributed PyTorch all-reduce over TCP | **Measured** across two Kubernetes nodes |
| Regression investigation for that workload | **Measured**; its first result was inconclusive |
| Soft-RoCE | **Not tested**: the installed WSL2 kernel has no `rdma_rxe` module |
| InfiniBand, hardware RoCE, SR-IOV, GPUDirect RDMA | **Documented only**: needs hardware |
| LACP, optical networking | **Documented only** |

The "AI/HPC hardware" page detects these features on the running machine and shows its evidence.
Cilium and Hubble do not see RDMA traffic: it bypasses the kernel, where eBPF programs run.

## RDMA

Remote Direct Memory Access lets a network card read and write another machine's memory without
involving either CPU in each transfer. It avoids copies and system calls, which gives low
latency and frees CPU time. It matters for training because every step waits for all-reduce.

**InfiniBand** is a separate network type with its own switches and credit-based flow control, so
a sender never overruns a receiver. A central *subnet manager* computes routes.

**RoCE v2** carries RDMA in UDP packets, port 4791, over Ethernet and IP. Ethernet may drop
packets, and many RDMA cards recover poorly from loss, so operators configure:

- **PFC**, which pauses a traffic class on a link. Misconfigured, it can spread congestion or
  deadlock.
- **ECN with DCQCN**, which marks packets early so that senders slow down.

**Soft-RoCE** implements RoCE v2 in software. It is good for learning the API and testing setup.
It uses the CPU, so its speed says nothing about hardware RDMA.

To test it, use a Linux machine or VM whose kernel includes `rdma_rxe`:

```
sudo modprobe rdma_rxe
sudo rdma link add rxe0 type rxe netdev eth0
ib_send_bw -d rxe0                 # on the server
ib_send_bw -d rxe0 <server-ip>     # on the client
```

These commands have not been run as part of this project.

## GPUDirect RDMA

Normally data goes from GPU memory to system memory to the network card. GPUDirect RDMA lets the
card access GPU memory directly over PCIe. It needs a supported NVIDIA GPU, an RDMA card, and
drivers for both. It works best when GPU and card share a PCIe switch.

## SR-IOV

One physical card presents itself as many *virtual functions*, and each can be given to a pod
or VM, which then bypasses the software switch. It needs support in the card, the BIOS and the
IOMMU. The cost is that such traffic also bypasses the CNI, so Cilium policy does not apply.

## Kubernetes operators

- **NVIDIA Network Operator** installs RDMA drivers, device plugins and secondary networks.
- **NVIDIA GPU Operator** installs GPU drivers, the container toolkit and GPU monitoring.

## LACP

Bundles several physical links into one logical link. Like ECMP, it hashes each flow onto one
member, so a single flow is limited to one link's speed. Both ends must agree on the bundle.
LACP works between directly connected devices, while ECMP works across routed paths.

## Optical networking

- **Transceivers** turn electrical signals into light. Range and fiber type depend on the module:
  multimode for short runs, single-mode for long ones.
- **DWDM** sends many wavelengths over one fiber pair.
- **Useful signals:** receive power, error counts before and after forward error correction.
  Rising corrected errors warn of a failing link before packets are lost.

None of this can be emulated by `netem`, which only delays, drops or limits packets.

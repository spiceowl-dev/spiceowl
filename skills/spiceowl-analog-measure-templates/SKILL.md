---
name: spiceowl-analog-measure-templates
description: Standardized Spectre multi-analysis testbench & measurement recipes for OTA/Op-Amp, Bandgap, LDO, Comparator, and ADC front-end so Agents capture all specs in one simulation pass without rewriting ad-hoc parsers.
---

# SpiceOwl 常见模拟电路标准化测量模板库（Analog Measure Templates）

受管 TB 仅保留本层激励、分析及直接引用。修改量测定义时更新登记配置并核对冻结输入。复用旧运行必须通过 `run_tb_ci` 的设计、模型、工况和量测身份检查。

本技能提供 5 类高频模拟电路的**一版多测 Spectre 分析打包模板**与**原生 SpiceOwl 波形提取口诀**，避免每次从头试错测试台语句或手写脆弱的 ASCII 正则脚本。

## 0. 通用提速铁律

1. **一次网表打包全部分析，优先 `output_format="psfbin"`**：把 `dcOp`、`dcOpInfo`、`stb`/`ac`、`noise`、`tran` 放在同一份测试台网表里一次跑完。
2. **原生读取，不手写正则解析器**：SpiceOwl 的 `spiceowl_direct_read`（`waveform_index`、`waveform_query`、`waveform_measure`、`waveform_cycles`）与 `spiceowl_adctools` 已原生支持 **PSF Binary 与 PSF ASCII**（含 `tran`、`ac`、`stb`、`noise`、`dc`、`dcOp`、`dcOpInfo`、`xf`、`sp`）。
3. **配合实时波形同步**：每测完一项关键瓶颈，立刻按 `chipdock-live-waveform-story` 推送对应调试波形给用户同步观看。

---

## 1. 运放 / OTA（5T-OTA、Folded-Cascode、Two-Stage Miller）

### 推荐单次打包分析语句（单位增益闭环 + `iprobe` 环路稳定性）
```spectre
// 环路断口（串联在反馈支路）
IP0 (vout vinn) iprobe

dcOp dc
dcOpInfo info what=oppoint where=rawfile
stbSim stb start=10 stop=10G dec=40 probe=IP0
noiseSim noise start=1k stop=100M dec=25 oprobe=VOUT_LOAD iprobe=VIN
tranSim tran stop=60n errpreset=conservative
```
> 若用电压源驱动差分/单端输入做噪声分析，使用 `noiseSim noise start=1k stop=100M dec=25 out=vout in=VIN`（视 Spectre 版本与端口命名微调）。

### 标准测量清单与原生调用
| 指标 | 数据集 | 信号 / 表达式 | 核对要点 |
|---|---|---|---|
| **DC 功耗 / 静态电流** | `dcOp.dc` | `VDD:p`（取负值） | 明确写清是否含偏置镜支路 `Mb/IB` |
| **MOS 工作区与饱和裕度** | `dcOpInfo.info` | `M*:id`, `gm`, `vds`, `vdsat`, `region` | 全部需 `region=2 (SAT)` 且 `|Vds|-|Vdsat| >= 30~50 mV` |
| **低频增益 A0 / UGBW / PM / GM** | `stbSim.stb` | `db20(loopGain)`, `phase(loopGain)` | 同步 `open_waveforms` 展示波特图并自动/手动标出 `UGBW` 与 `PM` |
| **输入等效噪声（1/f 与热噪）** | `noiseSim.noise` | `in`（按需查 `M1:fn`, `M3:fn` 贡献） | 点噪 `@1kHz`、`@1MHz` 与对数积分噪声 `µVrms` |
| **压摆率 SR / 1% 建立时间 / 过冲** | `tranSim.tran.tran` | `vinp`, `vout`（只放输入输出，勿混偏置轨） | 用 `x_min`/`x_max` 局部放大上升沿与下降沿 |
| **CMRR / PSRR / ICMR**（按需） | `acSim.ac` / `dcSweep.dc` | `db20(vout / vcm)` / `db20(vout / vdd)` | 仅在用户要求时追加，不盲目拖慢每轮迭代 |

---

## 2. 带隙基准源（Bandgap Reference）

### 推荐单次打包分析
```spectre
dcOp dc
dcOpInfo info what=oppoint where=rawfile
dcTemp dc param=temp start=-40 stop=125 step=5
dcLine dc param=vdd_val start=0.8 stop=1.4 step=0.02
acPsrr ac start=10 stop=100M dec=25
tranStart tran stop=20u errpreset=moderate
```

### 核心指标
- **温漂 TC (ppm/°C)**：`(Vmax - Vmin) / (Vnom * (Tmax - Tmin)) * 1e6`（从 `dcTemp` 提取 `vref`）
- **线性调整率 (mV/V)**：`ΔVref / ΔVDD`（从 `dcLine` 提取）
- **PSRR (dB @ DC / 1 kHz / 1 MHz)**：`-db20(vref / vdd)`（从 `acPsrr` 提取）
- **上电启动时间与零简并点防呆**：`tranStart` 检查 `vref` 从 0 V 爬升至 99% 目标值且无停留在 0 电流态。

---

## 3. 低压差线性稳压器（LDO）

### 推荐单次打包分析
- `dcOp` + `dcOpInfo`：检查功率管压降、静态电流 `Iq`、所有误差放大器管子饱和区；
- `stbSim`（**轻载 `Iload_min` 与重载 `Iload_max` 两个必测点**！）：检查最差相位裕度 `PM` 与增益裕度 `GM`；
- `tranLoad`（负载阶跃 `Iload_min ↔ Iload_max`，快速沿如 `100 ns`）：测下冲 `ΔV_undershoot`、过冲 `ΔV_overshoot` 与恢复建立时间；
- `acPsrr`：测 `1 kHz`、`100 kHz`、`1 MHz` 电源抑制比。

---

## 4. 比较器（Dynamic / Continuous Comparator）

### 核心测试与指标
- **时钟-输出传播延时 `t_pd`**：小过驱动（如 `ΔVin = 1 mV / 5 mV / 10 mV`）下 `clk` 50% 到 `voutp - voutn` 达到 50% `VDD` 的时间；
- **迟滞与输入失调**：慢斜坡或二分搜索翻转点；
- **回踢噪声（Kickback）**：带真实源阻抗 `Rs` 测输入节点尖峰幅度；
- **单次比较能耗（fJ/conv）**：对瞬态单周期 `VDD` 电流积分乘以 `VDD`。

---

## 5. ADC 前端 / 采样保持 / DAC（使用 `spiceowl_adctools`）

- 瞬态相干采样跑完后，**直接调用确定性工具 `spiceowl_adctools`**（零审批，不手写 FFT）：
  - `coherent_fft` 传入 samples、backend、sample_rate_hz、fundamental_hz，采样窗须涵盖整数周期。提取 **SNDR、SFDR、SNR、THD、ENOB** 及各次谐波；
  - `sine_fit4`：四参数正弦拟合残差；
  - `histogram_linearity`：DNL / INL；
  - `tran_metrics` / `ac_metrics` / `dc_op_metrics`：通用时域/频域/工作点无损提取。
- 波形窗口与报告中用 `series` 直接挂出相干频谱（dBc vs 归一化/实际频率）与局部建立误差波形。

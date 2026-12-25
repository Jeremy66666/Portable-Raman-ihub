# Portable Raman 机器学习

从 iHub 的 **+ → Services → MACHINE LEARNING → Machine_Learning** 选择模型。输入已完成实验的 `session_id`，例如从本机 `sessions` 复制文件夹名。将输出 `message` 连到 Text 查看结果。也可以直接从 Auto Focus、Line Scan、Grid Scan 或 Globus Transfer 连线，留空 ID 使用上游返回的那次实验。

## 用一次采集比较四个模型

打开 [06 Baseline vs V2](../iHub_Raman/portable_Raman_campaigns/06%20Baseline%20vs%20V2.icmp)，在 `baseline_compare` 填写已完成的会话目录名。运行后打开 **Text → Preview**。逐点明细保存在本机 `Machine_Learning/comparisons/`，每个测量点对应四行。单独运行此模板不会触发采集、上传或训练。

| 入口 | 模型 |
| --- | --- |
| `pca_svm_v2` | [PCA-SVM V2.1](../iHub_Raman/raman/ml_v2.py)，使用峰特征和参考谱投影 |
| `baseline_pca_svm` | PCA-SVM 对照 |
| `baseline_cnn` | DeepCNN 对照 |
| `baseline_ramanformer` | RamanFormer 对照 |

四个模型共用 V2 预处理和质控。程序核对会话保存的波数轴与校准，按像素扣暗并校正基线，再对齐到 330–3200 cm⁻¹ 的网格，间隔 2 cm⁻¹。通过质控后各组分以 0.50 为候选阈值。`UNKNOWN` 表示没有分数过阈值，`REJECTED` 表示未通过共用质控。拒判行的原始分数只供排查。计算准确率需要独立的样品真值。

在已配置的工作站上，从 Portable Raman 目录用 PowerShell 运行同一比较程序，替换示例会话名即可。

```powershell
Set-Location -LiteralPath '.\iHub_Raman'
$id = '替换为完整的会话目录名'
& '..\Portable_Raman_Environment\Scripts\python.exe' -B -E -s -X utf8 -c "from pathlib import Path; import sys; from raman.machine_learning import compare; print(compare(Path('../sessions'), sys.argv[1])['message'])" $id
```

[V2.1 训练](../iHub_Raman/train_pca_v2.py)和[基线训练](../iHub_Raman/train_baselines.py)使用本地参考数据。两个神经网络使用[固定版本的上游实现](https://github.com/asineesh/Benchmark_Raman_DeepLearning/tree/56b715e0dddcd3ef356777e3e539c14a19a7a0ca/models)，保留 [MIT 许可](../iHub_Raman/raman/benchmark_raman/LICENSE)。推理时程序会校验模型文件的哈希值。V2.1 需要 `models/pca_svm_v2_1/model.joblib`，四模型比较还需要 `models/literature_v1/` 下的 `pca_svm.joblib`、`deepcnn.pt` 和 `ramanformer.pt`。

## 归档模型

| 模型 | 归档版本 | 本地源代码 |
| --- | --- | --- |
| `pca_svm` | SVM4 v7 多标签分支。四个权重文件与 v5 相同，沿用归档的去重路径 | `source/pca_svm/training/` · `source/pca_svm/inference/` |
| `cnn` | CNN3_1，SE-ResNet1D v3 mixture | `source/cnn/training/` · `source/cnn/inference/` |
| `transformer` | Transformer5_1，ViT-1D v2 mixture | `source/transformer/training/` · `source/transformer/inference/` |

公开仓库包含 [iHub 接口](../iHub_Raman/raman/machine_learning.py)、[推理程序](../iHub_Raman/raman/ml_infer.py)和[整理工具](../iHub_Raman/organize_ml.py)。表格中的路径是本机目录。本目录不包含模型权重、研究数据、训练笔记本和历史脚本。运行推理需要先在本机准备对应的模型与环境。

### 归档模型的数据和输出

只分析已完成的 Auto Focus、Grid 或 1D 实测数据。每个测量点取最终光谱，Auto Focus 使用独立复测帧。每帧减去同一次采集的暗谱，去掉前 90 个像素后保留 1958 个值，按原模型处理基线和归一化。低信号会显示拒判原因，PCA-SVM 另检查重建误差。

三个分数依次对应 R6G、Methylene Blue（亚甲蓝）和 Adenine。各自达到 0.40 即标出该候选组分，无组分过阈值时显示 UNKNOWN。分数仅供研究，不代表浓度或已验证的化学鉴定。不同位置分开报告。对焦标准样品可能不属于训练类别。

## 文件说明

- `index.csv` 列出整理后的相对路径、原件路径和 SHA-256。`../Portable_Raman_Reference_Data/Research_20261027/Analysis/` 保留所有原件、旧权重和数据集。
- `source/` 保留历史脚本与笔记本。原有硬编码路径、训练副作用及实验版本未改动。纯物质和其他变体放在各模型的 variants 中。请在独立环境中复现实验。
- `benchmark/` 是旧 Figure 4 评测入口，使用独立数据划分和 0.50 阈值。历史结果有不同版本，切勿混合统计。基准脚本沿用原项目的数据目录要求。
- `models/` 保存各版本的推理权重及配置文件。iHub 通过 [machine_learning.py](../iHub_Raman/raman/machine_learning.py) 调用本机独立推理进程。

从已有归档恢复时，在 Portable Raman 目录用控制器 Python 运行 `iHub_Raman/organize_ml.py`。用 Python 3.14 创建 `Machine_Learning/.venv`，在该环境中安装 `requirements.txt`。整理工具保留原件，遇到工作副本有改动时停止并列出冲突。

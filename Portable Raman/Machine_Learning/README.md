# Portable Raman 机器学习

从 iHub 的 **+ → Services → MACHINE LEARNING → Machine_Learning** 选择模型。输入已完成实验的 `session_id`，例如从本机 `sessions` 复制文件夹名。将输出 `message` 连到 Text 查看结果。也可以直接从 Auto Focus 或 Globus Transfer 连线，留空 ID 使用上游返回的那次实验。

| 模型 | 归档版本 | 本地源代码 |
| --- | --- | --- |
| `pca_svm` | SVM4 v7 多标签分支。四个权重文件与 v5 相同，沿用归档的去重路径 | `source/pca_svm/training/` · `source/pca_svm/inference/` |
| `cnn` | CNN3_1，SE-ResNet1D v3 mixture | `source/cnn/training/` · `source/cnn/inference/` |
| `transformer` | Transformer5_1，ViT-1D v2 mixture | `source/transformer/training/` · `source/transformer/inference/` |

公开仓库包含 [iHub 接口](../iHub_Raman/raman/machine_learning.py)、[推理程序](../iHub_Raman/raman/ml_infer.py)和[整理工具](../iHub_Raman/organize_ml.py)。表格中的路径是本机目录。本目录不包含模型权重、研究数据、训练笔记本和历史脚本。运行推理需要先在本机准备对应的模型与环境。

## 数据和输出

只分析已完成的 Auto Focus、Grid 或 1D 实测数据。每个测量点取最终光谱，Auto Focus 使用独立复测帧。每帧减去同一次采集的暗谱，去掉前 90 个像素后保留 1958 个值，按原模型处理基线和归一化。低信号会显示拒判原因，PCA-SVM 另检查重建误差。

三个分数依次对应 R6G、Methylene Blue（亚甲蓝）和 Adenine。各自达到 0.40 即标出该候选组分，无组分过阈值时显示 UNKNOWN。分数仅供研究，不代表浓度或已验证的化学鉴定。不同位置分开报告。对焦标准样品可能不属于训练类别。

## 文件说明

- `index.csv` 列出整理后的相对路径、原件路径和 SHA-256。`../Portable_Raman_Reference_Data/Research_20261027/Analysis/` 保留所有原件、旧权重和数据集。
- `source/` 保留历史脚本与笔记本。原有硬编码路径、训练副作用及实验版本未改动。纯物质和其他变体放在各模型的 variants 中。请在独立环境中复现实验。
- `benchmark/` 是旧 Figure 4 评测入口，使用独立数据划分和 0.50 阈值。历史结果有不同版本，切勿混合统计。基准脚本沿用原项目的数据目录要求。
- `models/` 仅保存线上推理使用的七个权重及配置文件。iHub 通过 [ml_infer.py](../iHub_Raman/raman/ml_infer.py) 在本机独立进程运行，不启动训练、仪器或传输。

从已有归档恢复时，在 Portable Raman 目录用控制器 Python 运行 `iHub_Raman/organize_ml.py`。用 Python 3.14 创建 `Machine_Learning/.venv`，在该环境中安装 `requirements.txt`。整理工具保留原件，遇到工作副本有改动时停止并列出冲突。

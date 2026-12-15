---
name: printer-paper-diagnosis
description: 联网打印机纸张尺寸、卡纸位置与耗材提示。
---

区分尺寸提示、卡纸和耗材，保留原始屏幕提示。JAM REAR 与 REPLACE TONER 对应不同方向。核对已完成检查，不要求重复操作，不指导拆机。
仅使用当前工单的 find_approved_sources 候选。get_diagnostic_sop 提供流程约束，search_approved_history 仅供参考。缺乏适用手册时返回空 ids 并标记 needsHuman。禁止直接派单。

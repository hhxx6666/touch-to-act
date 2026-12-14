# Touch to Act

**不透明杯里有什么在动？** 一个只用 Python 标准库的触觉试探实验。助手先称重，再决定是否试探。它可以根据反馈加做一次试探、改变搬运方式，或在证据不足时放下杯子。每个结论都能回溯到对应的腕部受力观测。

[English](README.md) · [变更记录](CHANGELOG.md) · [MIT](LICENSE)

![三只等重不透明杯的侧向残余力波形与自适应试探决策流程](docs/probing-waveforms.svg)

## 立即运行

需要 Python 3.10 或更新版本，无需第三方依赖。不克隆仓库也能从 release 标签直接安装：

```bash
pip install https://github.com/hhxx6666/touch-to-act/archive/refs/tags/v0.3.0.tar.gz
touch-to-act --version
```

也可以在项目目录直接运行，或执行 `pip install -e .` 安装 `touch-to-act` 命令行入口：

```bash
python touch_to_act.py --scenario loose-object
python touch_to_act.py --replay
python touch_to_act.py --benchmark
python -m unittest -v
```

安装后也可直接运行 `touch-to-act --scenario loose-object` 或 `touch-to-act --version`。

第一条命令输出试探、答案、证据编号和搬运结果。第二条保留相同的称重观测和可选动作，仅替换轻探后的读数，再问同一个决策器下一步怎么做。两条回放分支都止于决策。第三条运行等重仿真对照，使用 `--details` 可取得每轮完整 JSON 轨迹。

## 同样是 443 g，下一步怎么做？

默认种子为 0。三只不透明杯使用同一组噪声参数，提起后的观测完全相同。表中的杯内配置是评估时才揭开的答案。

| 隐藏配置 | 轻探后的侧向残余力 RMS | 下一步动作 | 最终答案 |
| --- | ---: | --- | --- |
| 半杯液体 | 0.1376 N | 低加速度搬运 | 有类似液体晃动的迹象，观测 2 |
| 固定配重 | 0.0038 N | 加做较强的回程试探 | 在试探范围内未检测到内部运动，观测 3 |
| 可移动固体 | 0.0038 N | 加做较强的回程试探 | 有类似松动物体撞击的迹象，观测 3 |

轻探横移 2 cm。第二次试探沿原路回到起点，采用较高的预设加速度。控制器在停止后测半秒的侧向力均方根，在匀加速阶段测相邻采样的最大侧向力跳变。前者提供持续晃动的线索，后者提供短促碰撞的线索。较强的试探可以让轻探时仍停在原位的松动固体发生位移。空杯和易滑液体杯可用 `--scenario empty` 和 `--scenario slippery` 单独查看。

### 离线规则对照

每种协议使用相同的 12 个种子，每个种子有三只等重杯，共 36 轮。正确率的分母包含弃答。无试探时，规则策略按证据要求弃答。

| 协议 | 答对 / 总计 | 弃答 | 平均试探次数 | 无溢出搬运 |
| --- | ---: | ---: | ---: | ---: |
| 只称重 | 0 / 36 | 36 | 0 | 0 |
| 固定一次轻探 | 12 / 36 | 24 | 1 | 12 |
| 固定两次试探 | 36 / 36 | 0 | 2 | 36 |
| 按反馈决定何时停止 | 36 / 36 | 0 | 1.667 | 36 |

仿真使用阻尼摆近似液体、用一维滑动和碰撞近似松动固体，并用阈值模拟滑动与溢出。规则阈值按这组模拟信号设定。这些结果验证了实验流程的可区分性。真实液体与固体可能给出重叠的信号，适合用实测数据重新标定，保留弃答选项。

## 扰动条件下的策略对照

`stress` 仿真条件会改变传感器噪声、总质量、可移动载荷质量、夹持摩擦、滚动阻力和液体阻尼。同一随机种子的三只杯依然等重，使用相同的扰动参数。规则和高斯朴素贝叶斯共用种子 0–11 的评估样本。贝叶斯使用单独的随机流，在参考条件的 −32 至 −1 种子上校准。`touch-to-act:v2` 根据随机流和带符号的种子派生状态。

```sh
python touch_to_act.py --benchmark --condition stress --planner rules --seed 0 --trials 12
python touch_to_act.py --benchmark --condition stress --planner bayes --seed 0 --trials 12
```

| 主动试探策略，每种条件 36 轮 | 参考条件答对 | 扰动条件答对 | 扰动条件弃答 | 扰动条件平均试探次数 |
| --- | ---: | ---: | ---: | ---: |
| 规则 | 36 | 30 | 6 | 1.778 |
| 高斯朴素贝叶斯 | 36 | 26 | 4 | 1.944 |

两个扰动试验均未触发仿真中的掉落、溢出或策略错误。输出分别报告这些结果和分类正确率。加 `--details` 可查看每轮参数。液体黏度在仿真中用液体阻尼近似。

## 接入 GPT

在本机环境设置 `OPENAI_API_KEY`，然后运行以下命令。`--model` 或 `OPENAI_MODEL` 可以覆盖默认的 `gpt-5.4-mini`；如需通过企业网关、代理或兼容 Responses API 的本地服务调用，可同时设置 `OPENAI_BASE_URL`（默认 `https://api.openai.com/v1`）。

```bash
python touch_to_act.py --planner openai --scenario loose-object
python touch_to_act.py --planner openai --replay
python touch_to_act.py --planner openai --benchmark --trials 1
python touch_to_act.py --planner openai --benchmark --condition stress --seed 0 --trials 1
```

Responses API 只收到问题、已有观测和允许的动作。场景名称、种子与标准答案留在本地。API 返回动作、答案、证据编号和一句理由。发送前的固定动作由实验协议执行。模型选择的动作由本地程序校验。超时或非法决策时仿真会放下杯子。单次主动试验最多 3 次 API 请求，回放 2 次，每个评测种子最多 18 次。接口和异常路径已用模拟响应验证，真实模型表现仍待测量。

## 与已有工作有什么关系？

- **VLA-Touch** 已用 GPT-4o 和触觉反馈重新规划，并在真机上做过判断带盖杯是否有水、据此放置的任务。[论文第 4 节](https://arxiv.org/html/2507.17294v2#S4) · [GitHub](https://github.com/jxbi1010/VLA-Touch)
- 已有真机研究通过横向扰动与动态触觉估计容器内液体属性，也通过力和振动估计不透明容器内的固体颗粒属性。[RSS 2022](https://www.roboticsproceedings.org/rss18/p072.html) · [IROS 2023](https://arxiv.org/abs/2307.15646)
- 通过机器人动作获取回答所需的信息已有专门的任务和仿真评测。[Manipulation Question Answering](https://www.yuhongdeng.com/MQAweb)

本原型的切入点是把**等重盲测、试探预算对照和换读数回放**放进一个可运行的小实验。下一步是拿到独立的实测腕力记录，在同样的盲测协议下比较规则和 GPT 的正确率、弃答率及平均试探次数。


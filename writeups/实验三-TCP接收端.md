# 实验三　TCP 接收端

> 课程：计算机网络课程设计　　依据：《计算机网络课程设计实验指导书》第 7 章
> 姓名：______　　学号：______　　日期：2026-12-02
> 截图见 `02-截图/`，编号与正文引用一致。实际投入时间：____ 小时。

---

## 一、实验目的

1. 理解 32 位回绕序号（Wrap32）与 64 位绝对序号之间的换算关系，掌握「加法截断即回绕」与「检查点半圈还原」两种转换。
2. 实现 TCP 接收端 TCPReceiver：正确记录初始序号（ISN/零点），把带序号字节段换算为流索引后交付重组器。
3. 正确构造接收端回送报文：确认号（ackno）按「SYN + 已交付 + FIN」累计、窗口按可用容量封顶 65535 通告。
4. 处理 FIN 与 RST 两种连接控制语义，并以测试驱动开发（check2）验证功能正确性与性能基准。

---

## 二、实验说明

### 2.1 实验背景

实验二完成了接收方的两个底层部件：管「内存」的 ByteStream 与管「顺序」的 Reassembler。本实验在其上搭建 TCP 接收端 TCPReceiver，它对外表现为两个函数：把到达的报文段喂进重组器（`receive`），以及产出回送给对端的控制信息（`send`）。TCPReceiver 的核心职责是**在「32 位回绕序号」与「64 位流索引」之间架桥**——这是 TCP 序号空间有限（32 位）而字节流无限（64 位绝对序号）这一矛盾在接收端的落点。

### 2.2 实验环境

| 项目 | 配置 |
|---|---|
| 虚拟化平台 | VMware Workstation Pro 17.6.4（NAT 网络模式） |
| 操作系统 | Ubuntu 24.04 LTS，主机名 `lwk-VMware-Virtual-Platform` |
| 工具链 | g++ 13.3.0、cmake 3.28.3、clang-format / clang-tidy |
| 实验框架 | Stanford CS144 Minnow 2024 Winter（`CS144-2024-Minnow`，分支 main） |
| 工作目录 | `~/lab`（从共享目录 `/mnt/hgfs/CS144-2024-Minnow-main` 复制） |

### 2.3 接口设计

本实验需改动 3 个源文件，可改范围被严格限定：

- **wrapping_integers.hh**（图 3-1）：框架给出 `Wrap32` 类，`static Wrap32 wrap(uint64_t n, Wrap32 zero_point)` 与 `uint64_t unwrap(Wrap32 zero_point, uint64_t checkpoint) const` 两个函数仅声明未实现；`operator+` / `operator==` 已内联实现，`protected: uint32_t raw_value_` 保存原始 32 位值。**公开签名一行不能改**。
- **wrapping_integers.cc**（图 3-2）：`wrap` 与 `unwrap` 均为空实现（`// Your code here.` + `(void)` 占位），本实验要填满的就是这两个函数。
- **tcp_receiver.hh**（图 3-3）：公开方法 `receive` / `send` / `reassembler` / `reader` / `writer` 已定死，`private:` 区当前只有 `Reassembler reassembler_`。零点（ISN）无处存放，**唯一允许改 `.hh` 的地方**是 private 区加成员。
- **tcp_receiver.cc**（图 3-4）：`receive` 与 `send` 两个函数体为空，需本实验补齐。

需要实现的接口清单如下：

| 类 | 方法 | 语义 |
|---|---|---|
| Wrap32 | `wrap(n, zero_point)` | 绝对序号 n 加零点后截断为 32 位 |
| Wrap32 | `unwrap(zero_point, checkpoint)` | 还原出最接近检查点的绝对序号 |
| TCPReceiver | `receive(msg)` | 记录 ISN、换算流索引、交付重组器 |
| TCPReceiver | `send()` | 回送 ackno / window_size / RST |

### 2.4 数据结构与算法选型

**（1）零点存储：`std::optional<Wrap32>`**

| 方案 | 表达「未收到 SYN」 | 取舍 |
|---|---|---|
| `std::optional<Wrap32>` | 空即未连接 | ✅ 语义清晰，`has_value()` 直接判断 |
| 哨兵值（如 0） | 需另设 `bool` 标志 | 引入额外状态，易漏判 |
| 裸 `Wrap32` + `bool syn_` | 两个字段 | 状态冗余，不变量难维护 |

**结论**：选 `std::optional<Wrap32> isn_`。TCP 里"是否已收到 SYN"是与"ISN 值"正交的状态，`optional` 用「空」天然表达未握手，无需额外标志位。

**（2）序号换算：截断与半圈校正**

- **wrap**：`static_cast<uint32_t>(n + zero_point.raw_value_)`。加零点后只保留低 32 位即完成回绕，**无需取模**——无符号整数的截断语义天然等于 `mod 2³²`。
- **unwrap**：三步还原（无循环，O(1)）：
  1. 偏移量 `offset = raw_value_ - zero_point.raw_value_`，用 32 位减法，借位天然处理回绕；
  2. 候选 `candidate = (checkpoint & ~0xFFFFFFFF) + offset`，清掉检查点低 32 位得到「圈起点」，加偏移即得同一圈内的候选；
  3. 半圈校正：候选比检查点少超过 2³¹ 就加一圈，多超过 2³¹ 就减一圈，保证返回「最接近检查点」的那个。

| 方案 | 复杂度 | 取舍 |
|---|---|---|
| 圈起点 + 偏移 + 半圈校正 | O(1)，无循环 | ✅ 直接命中最近候选 |
| 暴力遍历所有候选 | O(2³²/2³²) 理论可行但需循环 | ✗ 违反"无循环"判据，低效 |
| 取模/除法 | O(1) | 可，但截断语义更直白 |

**结论**：wrap 用截断、unwrap 用半圈校正，均常数时间。减一圈前必须先判 `candidate >= FULL`，否则无符号下溢成天文数字（这是 `extra` 用例的陷阱）。

**（3）窗口：现算，不缓存**

`window_size = min(65535, writer().available_capacity())`，每次 `send()` 现算。理由：窗口是「字节流此刻还能收多少」的即时量，随交付与 `pop` 动态变化，缓存反而要维护一致性。字段为 16 位，须**先 `min` 到 65535 再 `static_cast<uint16_t>`**，直接赋大容量会回绕成小值。

---

## 三、实验内容

### 3.1 基线测试（测试驱动就绪）

在空实现下运行 `cmake --build build --target check2`，得到「红」基线：编译通过，但 `wrapping_integers_wrap` 用例断言失败（图 3-5）——`wrap(3 × 2³² + 17, Wrap32(15))` 期望 `Wrap32(32)`，实际返回 `Wrap32(0)`。空实现恒返回 0，无法完成「加零点 + 截断」的换算，失败原因明确、可定位，说明框架可跑、测试驱动就绪。

### 3.2 序号换算模块（wrap / unwrap）

按 2.4 选型实现 `wrap` 与 `unwrap`。核心点：

- `wrap`：一行写完，`n + zero_point.raw_value_` 相加后 `static_cast<uint32_t>` 截断。回绕自动发生——`wrap(UINT32_MAX + 1, Wrap32{19})` 回到 `19 + 1 = 20`。
- `unwrap`：偏移量 → 圈起点 → 半圈校正三步，减一圈前判 `candidate >= 2³²` 防下溢。

实现完成后 `ctest -R '^wrapping'` 全部通过（图 3-6）：`cmp` / `wrap` / `unwrap` / `roundtrip` / `extra` 5 个功能用例 + 编译共 6 项全 Passed。

### 3.3 接收端主体：零点 + 交付 + 确认号

在 `tcp_receiver.hh` 的 private 区加入 `std::optional<Wrap32> isn_ {}`，然后实现 `receive` 与 `send`：

- **记零点**：`isn_` 为空且该段带 SYN → 记下 `msg.seqno`；已有值后，后续 SYN 不得覆盖。
- **未连接就丢弃**：`isn_` 为空时整段返回（对应 `segment before SYN` 用例）。
- **三种编号差一位**：SYN 占绝对序号 0，载荷第 1 字节绝对序号为 1、流索引为 0，即 `流索引 = 绝对序号 - 1`。带 SYN 的段载荷首字节绝对序号直接取 1，否则用 `msg.seqno.unwrap(*isn_, checkpoint)`。
- **检查点**：`checkpoint = 1 + writer().bytes_pushed()`（「期待的下一字节」的绝对序号）。
- **交付**：`reassembler_.insert(流索引, msg.payload, msg.FIN)`。
- **确认号**：`ackno = wrap(1 + bytes_pushed + (已关闭 ? 1 : 0), *isn_)`；未收到 ISN 时 `ackno` 留空。

实现后 `recv_connect`、`recv_transmit` 全部通过（图 3-7、3-8）：`connect 1~6` 验证零点只认首个 SYN 与 ackno 累计，`transmit 1~5` 验证绝对序号换算流索引后的连续交付。

### 3.4 窗口通告

`send()` 中 `window_size = min<uint64_t>(65535, writer().available_capacity())`，先封顶再 cast。窗口按「字节流已写入未读」计算，重组器暂存区**不占**窗口——`recv_window` 里乱序段到达后窗口值不变即此口径。`recv_window` 全部通过（图 3-9）：窗口随交付递减、随 `pop` 回收、越界段丢弃。

### 3.5 乱序与补洞

乱序逻辑全在实验二的重组器里，本步**不需新代码**，仅验证索引换算的正确性。`recv_reorder` 通过（图 3-10）：乱序段先到时 ackno 不动（`bytes_pushed` 不涨），补洞后一次性推进。

### 3.6 FIN 与 RST

- **FIN**：不设独立关闭分支。FIN 只作为 `insert(..., is_last_substring)` 的最后一个参数随载荷下传，由重组器判断「是否已连续交付到流尾」再关闭字节流。若独立 `close()`，FIN 乱序先到时（`FIN but can't be assembled yet`）会提前关闭。
- **RST**：`receive` 里 `msg.RST` 置位即 `reader().set_error()` 并返回；`send()` 里 `RST = reader().has_error()` 回送错误标志。

`recv_close`、`recv_special` 全部通过（图 3-11、3-12）：覆盖 FIN 单独到达、FIN 与数据同段、SYN 前数据、FIN 乱序、缓冲满、RST 三例（`Stream error -> RST flag` / `No stream error -> no RST flag` / `RST flag set -> stream error`）。

### 3.7 全量验收与规范检查

运行 `cmake --build build --target check2`，29/29 全绿（图 3-13）：功能用例 25 个（实验二回归 13 + 本实验新增 12，其中 wrapping 5 / recv 7），另有编译、fixture 与速度测试项。吞吐 ByteStream 5.48 Gbit/s、Reassembler 10.34 Gbit/s，均远超 0.1 Gbit/s 基准。

`--target format` 对已符合 `.clang-format` 的代码无实质改动；`--target tidy` 无 error（图 3-14），仅报 3 条 warning，全在框架代码：`network_interface.hh:77` 的 `ethernet_address_` 未使用（属实验六/七的框架，本实验未用）、`byte_stream_helpers.cc` 的 2 条（实验二遗留）。对本实验交付的 `wrapping_integers.cc` 单独 `clang-tidy` 复跑确认 0 warning，实验代码干净。format 后复跑 check2 仍 29/29 全绿，确认未改坏。

---

## 四、实验体会

**（1）截断语义比显式取模更贴合硬件。** wrap 用 `static_cast<uint32_t>` 丢弃高位，本质就是 `mod 2³²`，一行写完、回绕自动发生。开始纠结要不要写 `% (1ULL << 32)`，实际无符号整数的截断已经隐含了这个语义，显式取模反而多余、易错。

**（2）三种序号差一位是最大的坑。** SYN 占绝对序号 0，于是「载荷首字节绝对序号 = 1、流索引 = 0」——绝对序号与流索引恒差 1。`recv_connect` 里 `connect 1` 差 1 的失败就是这个。正确做法是画一遍 SYN/载荷第 1 字节/第 2 字节在绝对序号与流索引两套坐标系下的对照表，再动手。

**（3）unwrap 的减一圈必须防下溢。** 半圈校正的「减一圈」分支若直接 `candidate -= 2³²`，当候选小于 2³² 时 `uint64_t` 下溢成天文数字。必须先判 `candidate >= 2³²`。这类错误在 checkpoint 处于 `UINT32_MAX` 附近的 `extra` 用例里稳定复现，靠肉眼很难发现。

**（4）FIN 交给重组器，而非接收端自己判。** 一开始想在 `receive` 里看到 FIN 就 `close()`，但 FIN 可能乱序先到、数据尚未组装完，提前关闭会违反「交付到流尾才关闭」的语义。正确做法是把 `is_last_substring` 作为 `insert` 的参数下传，让重组器（它知道流尾与已交付位置）统一判定。这体现了「谁掌握状态，谁负责决策」的分层原则。

**（5）先做序号换算再做接收端，测试驱动才走得顺。** wrapping_integers 模块独立、用例边界清晰（roundtrip、extra），先把它做绿，接收端就只需关心「记零点 + 差一位 + 三字段」，问题被限定在更小的范围。这与实验二「先 ByteStream 后 Reassembler」的节奏一致。

---

## 五、代码附录

### 5.1 wrapping_integers.cc

```cpp
#include "wrapping_integers.hh"

using namespace std;

Wrap32 Wrap32::wrap( uint64_t n, Wrap32 zero_point )
{
  return Wrap32 { static_cast<uint32_t>( n + zero_point.raw_value_ ) };
}

uint64_t Wrap32::unwrap( Wrap32 zero_point, uint64_t checkpoint ) const
{
  uint32_t offset = raw_value_ - zero_point.raw_value_;
  uint64_t candidate = ( checkpoint & ~0xFFFFFFFFULL ) + offset;
  const uint64_t HALF = 1ULL << 31;
  const uint64_t FULL = 1ULL << 32;
  if ( candidate + HALF < checkpoint ) {
    candidate += FULL;
  } else if ( candidate > checkpoint + HALF && candidate >= FULL ) {
    candidate -= FULL;
  }
  return candidate;
}
```

### 5.2 tcp_receiver.cc

```cpp
#include "tcp_receiver.hh"
#include <algorithm>

using namespace std;

void TCPReceiver::receive( TCPSenderMessage msg )
{
  // A. RST 优先
  if ( msg.RST ) {
    reader().set_error();
    return;
  }
  // B. 尚未收到 ISN（未握手）
  if ( !isn_.has_value() ) {
    if ( !msg.SYN ) {
      return;  // 无 SYN 的段直接丢弃
    }
    isn_ = msg.seqno;  // 记录 ISN（只认首个 SYN）
  }
  // C. 换算流索引
  uint64_t checkpoint = 1 + writer().bytes_pushed();
  uint64_t abs_seqno = msg.SYN ? 1 : msg.seqno.unwrap( *isn_, checkpoint );
  uint64_t stream_index = abs_seqno - 1;
  // D. 交付重组器（FIN 随载荷下传）
  reassembler_.insert( stream_index, msg.payload, msg.FIN );
}

TCPReceiverMessage TCPReceiver::send() const
{
  TCPReceiverMessage res {};
  res.RST = reader().has_error();
  if ( isn_.has_value() ) {
    uint64_t ack = 1 + writer().bytes_pushed() + ( writer().is_closed() ? 1 : 0 );
    res.ackno = Wrap32::wrap( ack, *isn_ );
  } else {
    res.ackno = nullopt;
  }
  res.window_size = static_cast<uint16_t>( min<uint64_t>( 65535, writer().available_capacity() ) );
  return res;
}
```

### 5.3 tcp_receiver.hh（仅新增 private 成员）

```cpp
class TCPReceiver
{
public:
  // ……公开方法签名保持不变（图 3-3）……

private:
  Reassembler reassembler_;
  std::optional<Wrap32> isn_ {};   // 本实验新增：记录初始序号（零点）
};
```

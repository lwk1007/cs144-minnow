# 实验四　TCP 发送端

> 课程：计算机网络课程设计　　依据：《计算机网络课程设计实验指导书》第 8 章
> 姓名：______　　学号：______　　日期：2026-12-06
> 截图见 `02-截图/`，编号与正文引用一致。实际投入时间：____ 小时。

---

## 一、实验目的

1. 掌握基于对端通告窗口的发送节奏控制：在「窗口余量、上游数据、单段上限」三重约束同时满足时才继续切段发送。
2. 掌握重传计时器的启动 / 停止 / 重启规则，理解「计时器只跟最早未确认段走」的设计，以及虚拟时间驱动下可确定性测试的超时逻辑。
3. 正确实现指数退避与连续重传计数，并能说清零窗口探测为何不退避（对端资源问题 vs 网络拥塞）。
4. 实现 SYN / FIN / RST 三类控制语义与在途队列的确认裁剪，并以测试驱动开发（check3）验证功能正确性、sanitizer 无告警与性能基准。

---

## 二、实验说明

### 2.1 实验背景

实验三完成了接收端，本实验实现其对称的另一半——TCP 发送端 TCPSender。接收端几乎全部现算（ackno、窗口即时推导），发送端则必须**保存「已经发出去什么」**，因为重传的前提是「记得自己发过」。指导书 8.2 的核心命题是：接收端能按索引重组乱序，所以发送端只需保证「每个字节至少送达一次」，**不必保证按序到达**。这一条把重传策略从「选择重传」降级为「重传最早的未确认段」，是整个实验能写出来的前提。

### 2.2 实验环境

| 项目 | 配置 |
|---|---|
| 虚拟化平台 | VMware Workstation Pro 17.6.4（NAT 网络模式） |
| 操作系统 | Ubuntu 24.04 LTS，主机名 `lwk-VMware-Virtual-Platform` |
| 工具链 | g++ 13.3.0、cmake 3.28.3、clang-format / clang-tidy |
| 实验框架 | Stanford CS144 Minnow 2024 Winter（`CS144-2024-Minnow`，分支 main） |
| 工作目录 | `~/lab`（从共享目录 `/mnt/hgfs/CS144-2024-Minnow-main` 复制） |

### 2.3 接口设计

本实验需改 2 个源文件，可改范围被严格限定：

- **tcp_sender.hh**（图 4-1）：框架给出 6 个方法（`make_empty_message` / `receive` / `push` / `tick` / 两个访问器 `sequence_numbers_in_flight` / `consecutive_retransmissions`）与 `using TransmitFunction = std::function<void(const TCPSenderMessage&)>`。`private:` 区只有 `input_` / `isn_` / `initial_RTO_ms_` 三项，窗口、队列、计时器无处存放，**唯一允许改 `.hh` 的地方**是 private 区加成员。
- **tcp_sender.cc**（图 4-2）：6 个空函数体（`// Your code here.`），本实验要填满的就是这 6 个函数。

需要实现的接口清单如下：

| 类 | 方法 | 语义 |
|---|---|---|
| TCPSender | `push(transmit)` | 填充窗口并发送，`transmit` 是「把消息交出去」的回调 |
| TCPSender | `receive(msg)` | 吸收确认号与窗口，裁剪在途队列，处理 RST |
| TCPSender | `tick(ms, transmit)` | 推进虚拟时间，到期重传最早未确认段并退避 |
| TCPSender | `make_empty_message()` | 造空段（只填 `seqno`，错误时填 `RST`） |
| TCPSender | `sequence_numbers_in_flight()` | 在途序号数（含 SYN / FIN 占位） |
| TCPSender | `consecutive_retransmissions()` | 连续重传次数 |

`TCPSenderMessage`（我方发出）字段：`seqno`（32 位）/ `SYN` / `payload` / `FIN` / `RST`，`sequence_length() = SYN + payload.size() + FIN`。`TCPReceiverMessage`（对端发来）：`ackno`（`optional<Wrap32>`，未建立连接时为空）/ `window_size`（`uint16_t`）/ `RST`。

### 2.4 数据结构与算法选型

**（1）坐标：绝对序号（uint64），对外发段才 wrap**

内部维护「下一个待发绝对序号」`next_abs_seqno_` 与「已确认绝对序号」`acked_abs_seqno_`，两者之差即 `sequence_numbers_in_flight()`。SYN 占绝对序号 0、FIN 占流尾再 +1，于是「SYN 发出后第一个数据字节的绝对序号是 1」，与接收端的口径完全对齐（差 1 即 `ackno` 永远错位）。

| 方案 | 复杂度 | 取舍 |
|---|---|---|
| 绝对序号 + 即时 wrap | O(1)，无回绕歧义 | ✅ 内部永远 64 位，只有对外发段才截断成 32 位 |
| 直接算 32 位 seqno | 回绕后无法比较大小 | ✗ 在途量、裁剪都需跨越回绕边界 |

**结论**：选绝对序号。`in-flight = next_abs_seqno_ - acked_abs_seqno_` 一行统一覆盖 SYN（1 位）与数据（N 字节）。

**（2）在途队列：有序队列（std::queue），按发送顺序**

| 方案 | 优点 | 缺点 |
|---|---|---|
| 有序队列（deque/queue） | 最早未确认段 = 队首，O(1)；重传即取队首 | 确认时从头裁剪，O(段数) |
| 按序号索引的 map | 定位快 | 找「最小未确认」要额外维护 |
| 环形缓冲 + 位图 | 省内存 | 需另存每段边界与标志位 |

**结论**：选有序队列。配套一个平行的 `std::queue<uint64_t>` 记录各段绝对起始序号，确认到达时「段末 ≤ ackno」整段出队。真正要小心的是**部分确认**：ackno 可能落在某段中间，此时只推进 `acked_abs_seqno_`、段本身保留——本版框架里「部分确认仍全段在途」的用例被 `#if 0` 禁用，按教科书式裁剪即可。

**（3）零窗口：发多少与退不退避分开判**

| 场景 | 可发量 | 退避 |
|---|---|---|
| 通告窗口 = 0 | 按 **1 字节**探测 | RTO **不加倍**、连续重传计数**不累加** |
| 通告窗口 = 1 | 1 字节 | 超时**要**加倍（2× → 4×） |

**结论**：用 `max(window, 1)` 统一算「能发多少」，用 `window == 0` 单独决定「退不退避」——两件事必须分开。零窗口是「对方缓冲区满」的对端资源问题，退避只会拖慢恢复。

**（4）虚拟时钟：不读系统时钟**

`tick(ms)` 累加 `timer_ms_`，到期判 `>=`（不是 `==`，因为一次 tick 可能跨过到期点）。初始 RTO 记入 `initial_RTO_ms_`，退避用「初始值 × 2ⁿ」，收到新数据确认时复位初始值并清零计数。这样测试可注入确定性的毫秒序列，完全可复现。

---

## 三、实验内容

### 3.1 基线测试（测试驱动就绪）

空实现下运行 `cmake --build build --target check3`，得到「红」基线（图 4-3）：前三实验的 25 个回归用例（byte_stream 6 + reassembler 7 + wrapping 5 + recv 7）全绿，然后停在 `send_connect` —— `expected a message, but none was sent`，因为空实现的 `push()` 连 SYN 都不发。失败点明确、可定位，说明框架可跑、测试驱动就绪。

### 3.2 发 SYN + 记序号（send_connect）

在 private 区先加最少的两个状态：`next_abs_seqno_`（初值 0）与 `acked_abs_seqno_`（初值 0）。`push()` 里 `next_abs_seqno_ == 0` 即未发 SYN，则 `make_empty_message()` 后置 `SYN = true` 发出；`make_empty_message()` 的 `seqno = Wrap32::wrap(next_abs_seqno_, isn_)`、`RST = writer().has_error()`。`receive()` 收到 `ackno == isn_+1` 时推进 `acked_abs_seqno_`，错误 ack（`isn`）不推进。

实现后 `send_connect` 全绿（图 4-4）：首次 push 发 SYN（seqno = isn、占 1 个在途序号）、SYN 被确认后在途归零、错误 ackno 不推进、确认后能发 8 字节数据段。

### 3.3 窗口填充与切段（send_transmit）

`push()` 改为三重约束循环：每段长 `n = min(窗口余量, 上游可用, MAX_PAYLOAD_SIZE=1000)`，任一条先到就停。发一段后 `in_flight` 增加、进下一轮，直到窗口满或没数据。窗口余量 = `peer_window_ - sequence_numbers_in_flight()`（窗口从 ackno 起算，不是从已发位置起算）。

实现后 `send_transmit` 全绿（图 4-5）：三次短写连续发、10000 轮随机短写、窗口 3 字节填满、立即写入受窗口限制等 5 组用例。

### 3.4 窗口边界与 FIN（send_window / send_close）

补 FIN 三态：`SYN + FIN`（流一开就关）、`数据 + FIN`（最后一段数据发完时窗口还够放 FIN，即 `window_avail ≥ n+1`）、`单独 FIN`（数据发完窗口满，等窗口空出后补发空 FIN 段）。用 `fin_sent_` 标志避免重复，FIN 占 1 个序号。

实现后 `send_window` 全绿（图 4-6）：窗口 0~999 随机 1000 轮、窗口 6 恰好填满、FIN 占窗口、有空间才捎带 FIN。`send_close` 全绿（图 4-7）：FIN 单独 / FIN 带数据 / SYN+FIN 同段 / FIN 被确认 / FIN 未确认 / FIN 重传。

### 3.5 计时器与重传（send_retx）

按指导书表 8-1 八条规则落地：发段时若计时器未运行则启动（剩余 = 当前 RTO）；到期重传队首段、连续重传计数 +1、RTO 翻倍、按新 RTO 重启；队列空则停表；收到**新数据**确认才复位 RTO 并清零计数。到期判 `>=` 而非 `==`（一次 tick 可能跨过到期点，且只触发一轮）。

实现后 `send_retx` 全绿（图 4-8）：SYN 两次退避后确认、SYN 退避至放弃（连续重传 > 8）、数据段退避至放弃、多次发送后重传最早（非最新）段、计时器正确性。

### 3.6 ACK 语义、零窗口与 RST（send_ack / send_extra）

- **ACK 裁剪**：ackno 先 `unwrap(isn_, next_abs_seqno_)` 成绝对序号，逐段判断「段末 ≤ ackno」出队；ackno 超出已发范围直接忽略且**不重置 RTO**；重复 / 过期 ACK 一律不动作。
- **零窗口**：`window = max(peer_window_, 1)` 定可发量，`peer_window_ == 0` 决定不退避不计数。
- **RST 双向**：收到 `RST = true` → `input_.set_error()`；我方流已错误 → 发出的段带 `RST = true`。

实现后 `send_ack` 全绿（图 4-9）：重复 ACK / 过期 ACK / 超范围 ACK 三个用例（第 4 组被 `#if 0` 禁用不计）。`send_extra` 全绿（图 4-10）：22 组用例，含计时器细节 5 组、零窗口不退避、满窗口要退避、非法 ackno 不重置 RTO、只有末段带 FIN、RST 三例、先收后发、队列空停表等。

### 3.7 全量验收与规范检查

运行 `cmake --build build --target check3`，全绿（图 4-11）：`100% tests passed, 0 tests failed out of 36`。功能用例 32 个（回归 25 + send 7），ctest 汇总 36 项含编译与速度测试夹具。吞吐 ByteStream 5.56 Gbit/s、Reassembler 10.57 Gbit/s，均远超 0.1 Gbit/s 基准。

`--target format` 对已符合 `.clang-format` 的代码无实质改动；`--target tidy` 无 error（图 4-12），仅报 3 条 warning 全在框架代码：`network_interface.hh:77` 的 `ethernet_address_` 未使用（实验六框架）、`byte_stream_helpers.cc` 的 2 条（实验二遗留）。对本实验交付的 `tcp_sender.cc` 单独 `clang-tidy` 复跑确认 0 warning。format 后复跑 check3 仍 36 项全绿，确认未改坏。

> 版本说明：本仓库 starter 为 minnow 2024 winter，`etc/tests.cmake` 只有 check0/1/2/3/5/6，**没有 check4**、`src/` 无 `tcp_connection.hh/.cc`——连接层由框架 `util/tcp_peer.hh` + `tcp_minnow_socket*` 提供。故实验四以 check3 的 32 例验收，指导书 8.5 的「全协议集成」留待实验五用 `apps/tcp_ipv4` 真实互操作完成。

---

## 四、实验体会

**（1）发送端比接收端难，难在「记忆」而非「计算」。** 接收端所有量都能即时推导，发送端却必须保存在途队列、计时器剩余、连续重传计数三份状态。一开始想省掉队列、用 `next - acked` 一个差值顶替，结果「SYN 是否在途」和「确认后序号不变」两种情形无法区分，最后老老实实建了队列。体会到：凡是「重传的前提是记得发过」，就必然需要一个显式的数据结构承载这份记忆。

**（2）计时器只跟最早未确认段走，是八条规则里最反直觉的一条。** 中途我习惯性地在「每次发新段」时重置计时器，结果 `send_extra` 的 `New segment shouldn't reset timer` 直接打回。正确的语义是：计时器盯着的是「最久没被确认的那个段」，发新段并不延长它的寿命；只有「新数据被确认」才重启。想通这一点，计时器就从一团乱麻变成单点状态。

**（3）零窗口的「发多少」和「退不退避」必须拆成两个判断。** 一开始用 `window == 0 ? 1 : window` 之后顺手在退避分支也写了 `rto_ *= 2`，零窗口探测就把 RTO 翻倍了。本质是零窗口代表「对方缓冲区满」的对端资源问题，不是网络拥塞，退避只会让恢复更慢。把 `max(window,1)` 和 `window != 0` 分开写，两处逻辑各司其职。

**（4）绝对序号 + 即时 wrap 是最省心的坐标。** 接收端实验三已经吃了「三种序号差一位」的亏，本实验沿用绝对序号（SYN=0、首字节=1），`seqno` 只在发出前 `wrap` 一次。结果 `ackno` 的换算一次做对，没有重蹈差 1 的覆辙。跨实验复用的经验比重新踩坑更值。

**（5）调试顺序决定收敛速度。** 按 connect → transmit → window/close → retx → ack/extra 的依赖链推进，每一步失败都能锁定在刚写的那小块；反过来先做 retx 会在「段根本没发对」的基础上调计时器，几乎不可能收敛。这与实验二「先 ByteStream 后 Reassembler」、实验三「先 wrap 后 receiver」一脉相承——**先无状态，后有时序**。

---

## 五、代码附录

### 5.1 tcp_sender.cc

```cpp
#include "tcp_sender.hh"
#include "tcp_config.hh"

using namespace std;

uint64_t TCPSender::sequence_numbers_in_flight() const
{
  return next_abs_seqno_ - acked_abs_seqno_;
}

uint64_t TCPSender::consecutive_retransmissions() const
{
  return consecutive_retransmissions_;
}

void TCPSender::push( const TransmitFunction& transmit )
{
  uint64_t window = ( peer_window_ == 0 ) ? 1 : peer_window_; // 零窗口按 1 探测

  Reader& reader = input_.reader();

  while ( sequence_numbers_in_flight() < window ) {
    TCPSenderMessage msg = make_empty_message();

    if ( next_abs_seqno_ == 0 ) {
      msg.SYN = true;
    }

    uint64_t remaining = window - sequence_numbers_in_flight();
    uint64_t reserved = msg.SYN ? 1 : 0;
    size_t payload_cap = static_cast<size_t>( remaining - reserved );

    size_t payload_len = static_cast<size_t>( reader.bytes_buffered() );
    if ( payload_len > payload_cap )
      payload_len = payload_cap;
    if ( payload_len > TCPConfig::MAX_PAYLOAD_SIZE )
      payload_len = TCPConfig::MAX_PAYLOAD_SIZE;
    if ( payload_len > 0 ) {
      msg.payload.assign( reader.peek().data(), payload_len );
      reader.pop( payload_len );
    }

    if ( reader.is_finished() && !fin_sent_ ) {
      uint64_t used = msg.sequence_length();
      if ( remaining - used >= 1 ) {
        msg.FIN = true;
        fin_sent_ = true;
      }
    }

    if ( msg.sequence_length() == 0 ) {
      break;
    }

    transmit( msg );
    outstanding_.push( msg );
    outstanding_abs_.push( next_abs_seqno_ );
    next_abs_seqno_ += msg.sequence_length();

    if ( !timer_running_ ) {
      timer_running_ = true;
      timer_ms_ = 0;
      rto_ = initial_RTO_ms_;
    }
  }
}

void TCPSender::receive( const TCPReceiverMessage& msg )
{
  if ( msg.RST ) {
    input_.set_error();
    return;
  }

  peer_window_ = msg.window_size;

  if ( !msg.ackno.has_value() ) {
    return;
  }

  uint64_t ack_abs = msg.ackno->unwrap( isn_, next_abs_seqno_ );
  if ( ack_abs > next_abs_seqno_ ) {
    return; // 不可能的 ackno，忽略且不重置 RTO
  }

  bool newly_acked = false;
  while ( !outstanding_.empty() && outstanding_abs_.front() + outstanding_.front().sequence_length() <= ack_abs ) {
    outstanding_.pop();
    outstanding_abs_.pop();
    newly_acked = true;
  }

  if ( newly_acked ) {
    acked_abs_seqno_ = ack_abs;
    consecutive_retransmissions_ = 0;
    if ( !outstanding_.empty() ) {
      timer_running_ = true;
      timer_ms_ = 0;
      rto_ = initial_RTO_ms_;
    } else {
      timer_running_ = false;
    }
  }
}

TCPSenderMessage TCPSender::make_empty_message() const
{
  TCPSenderMessage ret {};
  ret.seqno = Wrap32::wrap( next_abs_seqno_, isn_ );
  ret.RST = writer().has_error();
  return ret;
}

void TCPSender::tick( uint64_t ms_since_last_tick, const TransmitFunction& transmit )
{
  if ( !timer_running_ ) {
    return;
  }
  timer_ms_ += ms_since_last_tick;
  if ( timer_ms_ >= rto_ ) {
    if ( !outstanding_.empty() ) {
      transmit( outstanding_.front() ); // 重传最早未确认段
      if ( peer_window_ > 0 ) {
        consecutive_retransmissions_++;
        rto_ *= 2; // 零窗口不退避，RTO 不变
      }
    }
    timer_ms_ = 0;
  }
}
```

### 5.2 tcp_sender.hh（仅新增 private 成员）

```cpp
class TCPSender
{
public:
  // ……公开方法签名保持不变（图 4-1）……

private:
  ByteStream input_;
  Wrap32 isn_;
  uint64_t initial_RTO_ms_;

  uint64_t next_abs_seqno_  { 0 };    // 下一个待发绝对序号
  uint64_t acked_abs_seqno_ { 0 };    // 已确认到的绝对序号（单调前进）
  uint16_t peer_window_     { 1 };    // 对端通告窗口
  bool     fin_sent_        { false };// FIN 是否已发出

  std::queue<TCPSenderMessage> outstanding_ {};    // 在途段（按发送序）
  std::queue<uint64_t>         outstanding_abs_ {};// 各段绝对起始序号
  uint64_t timer_ms_ { 0 };                        // 计时器累计毫秒
  uint64_t rto_ { 0 };                             // 当前 RTO（重传翻倍）
  uint64_t consecutive_retransmissions_ { 0 };     // 连续重传计数
  bool     timer_running_ { false };               // 计时器是否运行
};
```

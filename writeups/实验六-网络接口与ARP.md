# 实验六　网络接口与地址解析

> 课程：计算机网络课程设计　　依据：《计算机网络课程设计实验指导书》第 10 章
> 姓名：______　　学号：______　　日期：2026-12-10
> 截图见 `实验六/02-截图/`，编号与正文引用一致。实际投入时间：____ 小时。

---

## 一、实验目的

1. 掌握 IP 地址到以太网地址的解析流程，实现 ARP 缓存（软状态）的建立、学习、过期与重建。
2. 理解软状态的语义：可丢失、可重建、仅为效率存在，并把它落到 5 秒请求抑制与 30 秒映射有效期两个时间约束上。
3. 掌握以太网帧的封装、按类型字段的分派，以及非本机帧的过滤规则。
4. 用自动化测试通过率、两组边界敏感性实验和真实内核 ARP 抓包，验证实现的时间行为与报文字段都正确。

---

## 二、实验说明

### 2.1 实验背景与原理

网络接口是协议栈与链路层之间的唯一通道。IP 数据报要发出去，必须先封装进以太网帧；帧头需要目的硬件地址，而上层只知道下一跳的 IP，于是要靠地址解析协议（ARP）把 IP 翻译成 MAC。

ARP 的工作方式是**广播询问、单播应答**：请求方广播“谁拥有某 IP”，拥有该地址的设备单播回复自己的硬件地址。本接口需要实现一张“下一跳 IP → 以太网地址”的映射缓存。这张缓存是**软状态**——它只为效率存在，全部丢失也能靠重新解析自然恢复，因此不承担正确性责任。这一性质直接推出两个设计要点：

- 条目要**过期**（本实验 30 秒），过期后重新解析；
- 同一地址的重复请求要**抑制**（本实验 5 秒内不再发第二个），否则短时间内会广播刷屏。

两个时间常量语义不同：5 秒约束“多久之内不再重复询问同一 IP”，30 秒约束“学到的映射能用多久”，必须实现为两个独立常量，不能共用。

收帧方向要做过滤与分派：不属于本机的帧（目的 MAC 既非本机也非广播）直接丢弃；属于本机的帧按帧头类型字段分派——IPv4 数据报解析后上交，ARP 报文解析后学习其中的映射（**请求与应答都要学习**），若请求正好在询问本机地址，还要回送应答。

### 2.2 实验环境

| 项目 | 配置 |
|---|---|
| 虚拟化平台 | VMware Workstation Pro 17.6.4（NAT 网络模式） |
| 操作系统 | Ubuntu 24.04 LTS，主机名 `lwk-VMware-Virtual-Platform` |
| 工具链 | g++ 13.3.0、cmake 3.28.3、tcpdump、arping |
| 实验框架 | Stanford CS144 Minnow 2024 Winter（分支 main） |
| 工作目录 | `~/lab`（从共享目录 `/mnt/hgfs/CS144-2024-Minnow-main` 复制） |
| 测试目标 | `cmake --build build --target check5`（只跑 `net_interface`） |

### 2.3 验收设计

`check5` 只跑 `net_interface` 这一组测试（外加一个 `compile with bug-checkers` 编译检查），共 6 个用例，不依赖传输层，可独立运行。除“全部通过”外，本实验额外设计了三层证据：

- **分组打印**：临时在测试源码里注入 `[GROUP n]` 标记，让 6 个用例逐条打印，把“全绿”拆成可核对的 6 步；
- **边界敏感性实验**：把测试里的时间常数故意挪动 10 ms / 2 s，看它“该失败”——证明实现确实卡在 5000 ms / 30000 ms 这两个阈值上，而不是恰好通过；
- **真实 ARP 对照**：自建栈跑在 TUN（三层设备）上，不产生以太网帧，ARP 只存在于 harness 的虚拟时空中。因此用本机内核的 ARP 做字段对照，验证请求帧的广播寻址、opcode、28 字节报文长度与应答帧的单播寻址。

---

## 三、实验内容

### 3.1 实现概览

需要实现三个方法，外加三个私有容器（数据结构选型说明见 3.1 末）：

| 方法 | 职责 | 关键约束 |
|---|---|---|
| `send_datagram(dgram, next_hop)` | 封装发出；未知地址时广播请求并排队 | 5 秒内同 IP 不重复请求；帧类型标 IPv4 |
| `recv_frame(frame)` | 过滤非本机帧、按类型分派、学习映射、回应答 | 30 秒有效期；请求与应答都学习；解析成功才上交 |
| `tick(ms)` | 推进虚拟时间，让过期映射与抑制记录失效 | 只累加参数，不读系统时钟 |

私有数据结构：

- `arp_cache_`：`unordered_map<uint32_t, pair<EthernetAddress, size_t>>`，下一跳 IP → (MAC, 学到时刻)；
- `last_req_ms_`：`unordered_map<uint32_t, size_t>`，IP → 上次发请求时刻，用于抑制窗口；
- `pending_`：`unordered_map<uint32_t, queue<InternetDatagram>>`，按下一跳 IP 分组排队待发数据报。

`send_datagram` 的判断顺序：①缓存命中且未过期 → 直接封装 IPv4 帧发出；②否则先入队；③5 秒内已问过同 IP → 抑制，一帧不发；④其余情况记下请求时刻并广播 ARP 请求（目标 MAC 全 0、目的 MAC 为广播）。`recv_frame`：先过滤非本机帧；ARP 帧解析成功且 `supported()` 后，无条件学习 sender 映射（请求、应答都学），若请求目标是本机则单播回 reply，然后立刻把队列中该 IP 名下的数据报全部发出；IPv4 帧解析成功才进接收队列。`tick` 只累加时间，再删掉过期的映射与抑制记录。

数据规模很小（只有有限个邻居），线性查找也够，但这里选了 `unordered_map`：一是查找是 O(1)，二是用 IP 的数值型 `uint32_t` 做键、天然去重，语义比 `vector` 清晰。

### 3.2 基线：先看失败长什么样（图 6-1）

实现前先跑一次 `check5` 确认起点干净。骨架实现三个方法都是空函数，`send_datagram` 什么都没发，测试在第一个动作后就卡住：

`ExpectationViolation: NetworkInterface was expected to send an Ethernet frame, but did not`，测试 `typical ARP workflow` 失败。这条日志同时给出了“期望帧”的完整字段模板——`dst=ff:ff:ff:ff:ff:ff`、`type=ARP`、`opcode=REQUEST`、`target=00:00:00:00:00:00/192.168.0.1`，等于把未命中缓存时的正确行为摆了出来（图 6-1）。

### 3.3 分组调试（图 6-2）

测试成功时近乎静默（只有 6 行构造接口的 DEBUG 打印），不利于核对。于是临时在测试源码里注入 `[GROUP n]` 标记，让 6 个用例逐条打印。六个用例分别是：典型 ARP 工作流、回应 ARP 请求、从请求学习映射、pending 映射 5 秒、active 映射 30 秒、不同映射互不干扰。全部打印并 `exit=0`，说明三件事都做对了：广播请求、应答回送、请求/应答双向学习（图 6-2）。

### 3.4 正式验收（图 6-3）

`check5` 输出 `2/2 Test #35: net_interface ... Passed 0.02 sec`，`100% tests passed, 0 tests failed out of 2`（第 1 个是 `compile with bug-checkers` 编译检查）。`network_interface.cc` 最终 156 行，落在指导书 100~150 行的参考规模附近（图 6-3）。

### 3.5 边界敏感性实验（图 6-4、图 6-5）

全绿只是必要不充分——它不能证明阈值就是 5000 ms / 30000 ms。于是做两组单变量实验，把测试里的时间常数挪动一点，看它**该失败**：

- **抑制窗口**：把 `Tick { 4990 }` 改成 `Tick { 5010 }`，累计时间越过 5 秒，此时应当重新广播请求，而测试期望 `no frame transmitted`，于是失败：`sent an Ethernet frame although none was expected`（图 6-4）。这反证抑制窗口正好是 5000 ms——若当初把两个常量共用一个，这一步会意外通过。
- **映射有效期**：把 `Tick { 11000 }` 改成 `Tick { 9000 }`，累计 29 秒还没到 30 秒，映射应当仍有效，而测试期望此时已过期、要重新 ARP，于是失败：`expected to send Ethernet frame, but did not`（图 6-5）。这反证有效期正好是 30000 ms。

两组实验的失败信息都落在预期位置，随后复原测试文件、重新编译，回到 `exit=0`。

### 3.6 真实 ARP 对照（图 6-6、图 6-7、图 6-8）

自建栈在 TUN 上不产生以太网帧，抓不到自己的 ARP，所以用本机内核的 ARP 做字段对照：

- 请求帧（图 6-6）：`tcpdump -e arp` 抓到 `00:50:56:c0:00:08 > ff:ff:ff:ff:ff:ff, ethertype ARP (0x0806) ... Request who-has 192.168.159.2 tell 192.168.159.1, length 46`——目的 MAC 是广播、ethertype 0x0806、opcode 1，与 `send_datagram` 里构造的请求帧一致。
- 应答帧（图 6-7）：VMware NAT 下 tcpdump 抓不到本机↔网关的 `is-at`（网关的探测广播刷屏、应答被 host 代理），改用 `arping -I ens33 -c 3 192.168.159.2`，直接得到 `Unicast reply from 192.168.159.2 [00:50:56:E4:61:04]`——单播应答、opcode 2，与 `recv_frame` 里回送的 reply 帧一致。
- 映射表（图 6-8）：`ip neigh show` 显示 `192.168.159.2 dev ens33 lladdr 00:50:56:e4:61:04 REACHABLE`，正是“学到的 IP↔MAC 映射”在内核里的实物形态，与 `arp_cache_` 一一对应。

### 3.7 规范与提交（图 6-9）

提交前依次执行 `format`、`tidy`、`check5` 复验（图 6-9，tidy 无 warning）。`git status` 只出现 `src/network_interface.cc` 和 `src/network_interface.hh` 两个文件，提交 `39cbe90`「实现网络接口：ARP 缓存软状态、请求抑制与以太网帧收发」，2 文件 +148/-40，已推送远程。

### 3.8 回归（图 6-10）

实验六只动了 `network_interface`，但 `.hh` 加了私有成员，必须确认没连带破坏前面的实验。跑 `check1 check2 check3` 全绿（图 6-10）：check1 17 项、check2 29 项、check3 36 项，`100% tests passed`，性能仍稳定（ByteStream 5.4~5.7 Gbit/s、Reassembler 9.7~10.5 Gbit/s）。不跑 `check6`，因为它等于 `net_interface + router`，路由器是实验七的内容，还没实现。

---

## 四、实验体会

这个实验的代码量不大，但“想清楚”的密度很高。最难的不是 ARP 的报文格式，而是**软状态**这个设计思想怎么落到两个时间常量上。一开始很容易把 5 秒和 30 秒混成一个变量，或者用 30 秒去套“多久能再问一次”。这两个常量的语义完全不同：一个管“能不能再发请求”，一个管“学到的映射还能不能用多久”。两组边界敏感性实验（图 6-4、图 6-5）就是专门用来把这一点钉死的——如果共用了一个常量，改 `Tick` 时就会意外通过，暴露错误。

第二个容易漏的是**请求也要学习**。直觉上“只有应答才值得学”，但 RFC 826 里请求的 sender 字段同样带了一对合法映射，学到它能让后续发出的数据报少一次解析。测试的 `learn from ARP request` 用例专考这一点，漏了就过不了。

第三个坑是**队列的生命周期**。目的 MAC 未知时，同一下一跳 IP 名下可能排队多条数据报，学到映射后必须把它们**全部、且只发一次**发出去，发完清空。漏了“只发一次”，紧接着的 `ExpectNoFrame` 就会失败。

此外还有几个工程细节：`-Weffc++` 要求每个数据成员都带 `{}` 默认初始化器，否则编译直接报错；2024 版框架的接口（`transmit`、`void recv_frame`、`parse(msg, buffers)`、自由函数 `serialize`）与网上流传的 2020/2021 版（`maybe_send`、返回 `optional` 的 `recv_frame`、`header()` 访问器）差异很大，参考时不能直接照搬；以及 git 在 Windows 下不读 `HTTP_PROXY` 环境变量，必须显式指定 `http.proxy` 才能推上去。

**遗留缺陷**：`pending_` 队列没有实现“请求超时丢弃”。真实设备在 ARP 应答迟迟不来时会丢队列并回送不可达报文，指导书 10.4.2 明确说明本课程设计不要求实现该超时，只需保证队列不被重复请求撑爆——抑制窗口已经保证了这一点。若长期收不到应答，队列会持续增长，这是已知边界，非评分项。

---

## 五、代码附录

### 5.1 network_interface.hh

```cpp
#pragma once

#include <cstddef>
#include <memory>
#include <queue>
#include <string_view>
#include <unordered_map>
#include <utility>

#include "address.hh"
#include "ethernet_frame.hh"
#include "ipv4_datagram.hh"

// A "network interface" that connects IP (the internet layer, or network layer)
// with Ethernet (the network access layer, or link layer).

class NetworkInterface
{
public:
  // An abstraction for the physical output port where the NetworkInterface sends Ethernet frames
  class OutputPort
  {
  public:
    virtual void transmit( const NetworkInterface& sender, const EthernetFrame& frame ) = 0;
    virtual ~OutputPort() = default;
  };

  // Construct a network interface with given Ethernet (network-access-layer) and IP (internet-layer)
  // addresses
  NetworkInterface( std::string_view name,
                    std::shared_ptr<OutputPort> port,
                    const EthernetAddress& ethernet_address,
                    const Address& ip_address );

  // Sends an Internet datagram, encapsulated in an Ethernet frame (if it knows the Ethernet destination
  // address). Will need to use ARP to look up the Ethernet destination address for the next hop.
  void send_datagram( const InternetDatagram& dgram, const Address& next_hop );

  // Receives an Ethernet frame and responds appropriately.
  void recv_frame( const EthernetFrame& frame );

  // Called periodically when time elapses
  void tick( size_t ms_since_last_tick );

  // Accessors
  const std::string& name() const { return name_; }
  const OutputPort& output() const { return *port_; }
  OutputPort& output() { return *port_; }
  std::queue<InternetDatagram>& datagrams_received() { return datagrams_received_; }

private:
  // Human-readable name of the interface
  std::string name_;

  // The physical output port (+ a helper function `transmit` that uses it to send an Ethernet frame)
  std::shared_ptr<OutputPort> port_;
  void transmit( const EthernetFrame& frame ) const { port_->transmit( *this, frame ); }

  // Ethernet (known as hardware, network-access-layer, or link-layer) address of the interface
  EthernetAddress ethernet_address_;

  // IP (known as internet-layer or network-layer) address of the interface
  Address ip_address_;

  // Datagrams that have been received
  std::queue<InternetDatagram> datagrams_received_ {};

  // ===== ARP 缓存（软状态）=====
  static constexpr size_t ARP_SUPPRESS_MS = 5000; // 同一 IP 的请求抑制窗口
  static constexpr size_t ARP_TTL_MS = 30000;     // 学到的映射有效期

  // 累计虚拟时间（只由 tick 推进，不读系统时钟）
  size_t now_ms_ {};

  // IP -> (硬件地址, 学到时刻)
  std::unordered_map<uint32_t, std::pair<EthernetAddress, size_t>> arp_cache_ {};

  // 等待解析的下一跳 IP -> 排队的数据报
  std::unordered_map<uint32_t, std::queue<InternetDatagram>> pending_ {};

  // IP -> 上次发出请求的时刻（用于抑制）
  std::unordered_map<uint32_t, size_t> last_req_ms_ {};
};
```

### 5.2 network_interface.cc

```cpp
#include "network_interface.hh"

#include "arp_message.hh"
#include "exception.hh"
#include "parser.hh"

#include <iostream>

using namespace std;

NetworkInterface::NetworkInterface( string_view name,
                                    shared_ptr<OutputPort> port,
                                    const EthernetAddress& ethernet_address,
                                    const Address& ip_address )
  : name_( name )
  , port_( notnull( "OutputPort", move( port ) ) )
  , ethernet_address_( ethernet_address )
  , ip_address_( ip_address )
{
  cerr << "DEBUG: Network interface has Ethernet address " << to_string( ethernet_address ) << " and IP address "
       << ip_address.ip() << "\n";
}

void NetworkInterface::send_datagram( const InternetDatagram& dgram, const Address& next_hop )
{
  const uint32_t nh_ip = next_hop.ipv4_numeric();

  // 1. 缓存命中且未过期：直接封装 IPv4 帧发出
  if ( arp_cache_.count( nh_ip ) ) {
    auto [mac, updated] = arp_cache_[nh_ip];
    if ( now_ms_ - updated < ARP_TTL_MS ) {
      EthernetFrame eth {};
      eth.header.src = ethernet_address_;
      eth.header.dst = mac;
      eth.header.type = EthernetHeader::TYPE_IPv4;
      eth.payload = serialize( dgram );
      transmit( eth );
      return;
    }
    arp_cache_.erase( nh_ip );
  }

  // 2. 未知 / 已过期：先排队
  pending_[nh_ip].push( dgram );

  // 3. 5 秒内已问过同一 IP：抑制，不再广播
  if ( last_req_ms_.count( nh_ip ) && now_ms_ - last_req_ms_[nh_ip] < ARP_SUPPRESS_MS ) {
    return;
  }

  // 4. 广播 ARP 请求
  last_req_ms_[nh_ip] = now_ms_;
  ARPMessage req {};
  req.opcode = ARPMessage::OPCODE_REQUEST;
  req.sender_ethernet_address = ethernet_address_;
  req.sender_ip_address = ip_address_.ipv4_numeric();
  req.target_ethernet_address = {};
  req.target_ip_address = nh_ip;

  EthernetFrame arp_frame {};
  arp_frame.header.src = ethernet_address_;
  arp_frame.header.dst = ETHERNET_BROADCAST;
  arp_frame.header.type = EthernetHeader::TYPE_ARP;
  arp_frame.payload = serialize( req );
  transmit( arp_frame );
}

void NetworkInterface::recv_frame( const EthernetFrame& frame )
{
  const auto& hdr = frame.header;

  // 1. 不是发给本机、也不是广播：丢弃
  if ( hdr.dst != ethernet_address_ && hdr.dst != ETHERNET_BROADCAST ) {
    return;
  }

  // 2. ARP 帧
  if ( hdr.type == EthernetHeader::TYPE_ARP ) {
    ARPMessage msg {};
    Parser p { frame.payload };
    msg.parse( p );
    if ( p.has_error() || not msg.supported() ) {
      return;
    }

    // 3. 无条件学习 sender 的映射（请求、应答都学）
    const uint32_t sip = msg.sender_ip_address;
    arp_cache_[sip] = { msg.sender_ethernet_address, now_ms_ };

    // 4. 问的是本机 IP：单播回一个应答
    if ( msg.opcode == ARPMessage::OPCODE_REQUEST && msg.target_ip_address == ip_address_.ipv4_numeric() ) {
      ARPMessage reply {};
      reply.opcode = ARPMessage::OPCODE_REPLY;
      reply.sender_ethernet_address = ethernet_address_;
      reply.sender_ip_address = ip_address_.ipv4_numeric();
      reply.target_ethernet_address = msg.sender_ethernet_address;
      reply.target_ip_address = msg.sender_ip_address;

      EthernetFrame rf {};
      rf.header.src = ethernet_address_;
      rf.header.dst = msg.sender_ethernet_address;
      rf.header.type = EthernetHeader::TYPE_ARP;
      rf.payload = serialize( reply );
      transmit( rf );
    }

    // 5. 该 IP 名下排队的数据报全部发出，然后清空
    if ( pending_.count( sip ) ) {
      while ( not pending_[sip].empty() ) {
        auto d = pending_[sip].front();
        pending_[sip].pop();
        EthernetFrame eth {};
        eth.header.src = ethernet_address_;
        eth.header.dst = msg.sender_ethernet_address;
        eth.header.type = EthernetHeader::TYPE_IPv4;
        eth.payload = serialize( d );
        transmit( eth );
      }
      pending_.erase( sip );
    }
    return;
  }

  // 6. IPv4 帧：解析成功才上交
  if ( hdr.type == EthernetHeader::TYPE_IPv4 ) {
    InternetDatagram dgram {};
    Parser p { frame.payload };
    dgram.parse( p );
    if ( not p.has_error() ) {
      datagrams_received_.push( dgram );
    }
  }
}

void NetworkInterface::tick( const size_t ms_since_last_tick )
{
  now_ms_ += ms_since_last_tick;

  // 过期映射失效
  for ( auto it = arp_cache_.begin(); it != arp_cache_.end(); ) {
    if ( now_ms_ - it->second.second >= ARP_TTL_MS ) {
      it = arp_cache_.erase( it );
    } else {
      ++it;
    }
  }

  // 抑制窗口到期，允许重新询问
  for ( auto it = last_req_ms_.begin(); it != last_req_ms_.end(); ) {
    if ( now_ms_ - it->second >= ARP_SUPPRESS_MS ) {
      it = last_req_ms_.erase( it );
    } else {
      ++it;
    }
  }
}
```

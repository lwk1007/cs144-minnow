# 实验七　IP 路由器与分组转发

> 课程：计算机网络课程设计　　依据：《计算机网络课程设计实验指导书》第 11 章
> 姓名：______　　学号：______　　日期：2026-12-10
> 截图见 `实验七/02-截图/`，编号与正文引用一致。实际投入时间：____ 小时。

---

## 一、实验目的

1. 掌握路由表的组织方式，实现最长前缀匹配，使默认路由作为兜底而不掩盖更具体的表项。
2. 掌握生存时间（TTL）递减与丢弃策略的正确位置与时机，理解"先递减、减为零则丢弃"在边界上的含义。
3. 理解"直接交付"与"经下一跳转发"两种动作的区别，以及多接口拓扑下出口的选择依据。
4. 处理按位运算的边界情形（`/0`、`/32`），避免移位未定义行为，并用自动化测试、边界反证与掩码验证三层证据确认实现。

---

## 二、实验说明

### 2.1 实验背景与原理

路由器与主机同处一个工程，但只做网络层及以下：它不关心载荷是什么，只做一件事——为每个到达的分组查表选出出口与下一跳，并把 TTL 减一。正是这种"只做最少的事"的设计，使互联网能扩展到今天的规模。

路由表每条表项由四部分组成：目的网络前缀、前缀长度、动作（直接交付或经某下一跳转发）、出口接口。分组到达后用目的地址查表，选择**匹配且前缀最长**的一条。

- **最长前缀匹配**：匹配指目的地址的高 N 位与前缀相同。同一地址可能匹配多条表项（例如既有 `0.0.0.0/0` 又有 `192.168.0.0/24`），必须取前缀最长者。若取"第一个匹配项"，默认路由会把具体表项全部掩盖，分组被导向默认网关。
- **掩码构造**：把"高 N 位为 1、其余为 0"的掩码与两个地址分别按位与再比较。`N = 0` 需要左移 32 位、`N = 32` 需要左移 0 位，前者恰是未定义行为的高发点，必须单独处理。
- **TTL**：每台路由器转发前减一，减为零则丢弃，用于防止分组在环路上无限循环。难点在边界：若先判断后递减，本应丢弃的分组会被转发出去并在路径上多存活一跳；若对 `ttl = 0` 直接递减，则会下溢成 255 被继续转发。
- **直接交付的下一跳**：直连网络不需要经过另一台路由器，但网络接口仍需要一个下一跳地址来解析硬件地址。此时下一跳就是分组自身的目的地址；写成接口地址或空值，会表现为"路由查到但发不出去"。

### 2.2 实验环境

| 项目 | 配置 |
|---|---|
| 虚拟化平台 | VMware Workstation Pro 17.6.4（NAT 网络模式） |
| 操作系统 | Ubuntu 24.04 LTS，主机名 `lwk-VMware-Virtual-Platform` |
| 工具链 | g++ 13.3.0、cmake 3.28.3、python3 |
| 实验框架 | Stanford CS144 Minnow 2024 Winter（分支 main） |
| 工作目录 | `~/lab`（从共享目录 `/mnt/hgfs/CS144-2024-Minnow-main` 复制） |
| 测试目标 | `cmake --build build --target check6`（`net_interface` + `router`） |

### 2.3 验收设计

`check6` 跑两组测试：`net_interface`（实验六，已通过，不能破坏）与 `router`（本实验）。`router` 测试是一个单文件的模拟拓扑：一台路由器带 7 个接口，连接 6 台主机与多个网段，配置 9 条路由，覆盖四类考点——两台普通主机互访、默认路由出网、HS 网段的重叠前缀（`/17` `/18` `/19`）、同网段主机互访，以及 TTL 边界（`ttl = 1` 与 `ttl = 0`）。

除"全部通过"外，本实验另做两层证据：

- **TTL 顺序反证**：把"先判断 `ttl <= 1` 再递减"临时改成"先递减、只判断 `== 0`"，重跑应失败，证明实现确实卡在正确的顺序上；
- **掩码公式验证**：用一个独立脚本对 `/0`、`/8`、`/16`、`/17`、`/24`、`/32` 逐一打印掩码，确认边界没有未定义行为。

---

## 三、实验内容

### 3.1 实现概览

需要实现两个公开方法与一个私有转发方法，另加一个路由表容器：

| 方法 | 职责 | 关键约束 |
|---|---|---|
| `add_route(prefix, len, next_hop, iface)` | 向路由表加入一条表项 | 允许同前缀不同长度的表项共存 |
| `route()` | 遍历所有接口，取出已到达的数据报逐个转发 | 从 `datagrams_received()` 取走并清空 |
| `route_one_datagram(dgram)` | 递减 TTL、最长前缀匹配、交给出口接口 | 递减先于判断；无匹配丢弃 |

私有数据结构：一个 `struct Route`（前缀、前缀长度、可选的下一跳、出口接口下标）与一个 `std::vector<Route> _routes`。`route_one_datagram` 作为私有成员方法，放在 `router.hh` 中声明、`router.cc` 中定义，公开接口一个都不动。

转发单个分组的分支顺序是固定的：①`ttl <= 1` 则丢弃；②否则 `--ttl`；③遍历路由表，用掩码判断匹配并保留前缀最长者；④无匹配则丢弃；⑤下一跳取表项的 `next_hop`（为空则取分组目的地址）；⑥重算首部校验和；⑦从命中表项的 `interface_num` 发出。

**数据结构选型**：路由表用 `vector` 线性查找，每个分组 O(N)。本实验 N = 9，线性查找完全可接受，且实现直观、不易出错。备选方案是前缀树（trie），查询 O(32)、与表项数无关，但代码量和出错面都显著增加。指导书 11.3 明确"先让正确实现通过测试，再考虑优化"，因此这里选线性查找，把正确性与可读性放在性能之前。

### 3.2 基线：先看失败长什么样（图 7-1）

实现前先跑一次 `check6` 确认起点干净。骨架里 `add_route` 与 `route` 都是空函数，`route()` 不做任何转发：

`applesauce` 向 `cherrypie` 发一个数据报，帧到达路由器 `eth0` 后没有任何后续动作，`cherrypie` 收不到期望的分组，测试报 `Host cherrypie did NOT receive an expected Internet datagram ... ttl=63`，`67% tests passed, 1 tests failed out of 3`（图 7-1）。这条日志同时说明了期望：路由器必须把 TTL 从 64 减到 63，并从正确的接口转发出去。

### 3.3 正式验收（图 7-2）

实现完成后 `check6` 输出 `3/3 Test #35: net_interface ... Passed`、`Test #36: router ... Passed`，`100% tests passed, 0 tests failed out of 3`（第 1 个是 `compile with bug-checks` 编译检查）。`router.cc` 最终 81 行，其中核心逻辑约 40 行，其余是框架保留的注释与空行（图 7-2），落在指导书"不足二十行很可能遗漏边界"的提示之上、又远未到冗余的程度。

### 3.4 边界敏感性实验（图 7-3、图 7-4）

全绿是必要不充分——它不能证明 TTL 顺序与掩码边界真的被测试约束。于是做两组实验。

- **TTL 顺序反证**：把 `ttl <= 1` 改成 `ttl == 0`（等价于"先递减、只判零"的错误写法），重新编译后重跑。测试里 `ttl = 1` 的分组本应在这一跳被丢弃，却被减成 0 后继续转发，`default_router` 收到一个 `ttl=0` 的意外分组，报 `Host default_router received unexpected Internet datagram ... ttl=0`，`exit=1`（图 7-3）。这反证 `<= 1` 的判断是真约束：`ttl = 0` 若直接递减会下溢成 255，`ttl = 1` 会多存活一跳。复原后重新编译，回到 `exit=0`。
- **掩码公式验证**：用独立脚本对六个前缀长度打印掩码，得到 `/0 -> 0x00000000`、`/8 -> 0xff000000`、`/16 -> 0xffff0000`、`/17 -> 0xfffe0000`、`/24 -> 0xffffff00`、`/32 -> 0xffffffff`（图 7-4），确认 `/0` 与 `/32` 两个边界都按预期处理、没有触发移位未定义行为。

值得一提的是，掩码验证脚本本身也踩过一次坑：Python 的整数是任意精度，`0xFFFFFFFF << 24` 不会截断到 32 位，第一版脚本直接打印出一个超出 32 位的大数，数值全错。加上 `& 0xFFFFFFFF` 强制截断后才得到正确结果。这件事恰好说明 C++ 里"`uint32_t` 左移自动截断"是语言特性，不能想当然地搬到其它语言上。

### 3.5 规范与提交（图 7-5）

提交前依次执行 `format`、`tidy`、`check6` 复验：`format` 统一风格（把长三元表达式按 120 列重排），`tidy` 全部 `Built target` 无 warning（含 `tidy_src__router.cc`），`check6` 仍是 `100% tests passed, 0 tests failed out of 3`（图 7-5）。`git status` 只出现 `src/router.cc` 与 `src/router.hh` 两个文件，公开接口未改动。最终提交为 `5b2399c`（实现）与 `a364046`（format 微调），已推送远程。

### 3.6 回归（图 7-6）

实验七只动了 `router`，但 `router.hh` 新增了私有成员，必须确认没有连带破坏前面的实验。跑 `check1 check2 check3 check5` 全绿（图 7-6）：check1 17 项、check2 29 项、check3 36 项（`36/36 Passed`）、check5 2/2，全部 `100% tests passed`。性能基本稳定（ByteStream 5.31 / 5.57 / 5.51 Gbit/s，Reassembler 10.32 / 9.73 / 9.83 Gbit/s），说明 `route_one_datagram` 的引入没有影响传输层的吞吐。

---

## 四、实验体会

这个实验的代码很短，但边界密度很高。**最容易出错、也最值得反思的是 TTL 的处理顺序**。指导书反复强调"递减必须先于判断"，照字面写就是 `--ttl; if (ttl == 0) return;`。但这条规则只对 `ttl >= 2` 成立：`ttl = 0` 的分组一递减就下溢成 255，反而会被转发出去。测试里专门放了 `ttl = 0` 与 `ttl = 1` 两个用例，正是用来抓这个下溢。最终的写法是 `if (ttl <= 1) return;`——把"已经过期"和"这一跳过期"合并成一个判断，一次挡掉两个边界。TTL 顺序反证（图 7-3）就是用来证明这个 `<= 1` 不是"恰好过测试"，而是被测试真正约束的。

**第二个难点是掩码的未定义行为**。`/0` 要左移 32 位、`/32` 要左移 0 位，前者在 C++ 里是 UB。常见写法 `0xFFFFFFFF << (32 - N)` 在 `N = 0` 时直接踩雷，可能得到任意结果。我把 `/0` 与 `/32` 单独提出、`1..31` 才走移位，掩码验证（图 7-4）逐个前缀确认了这一点。这里还有一层认知：C++ 的 `uint32_t` 左移会自动截断到 32 位，而 Python 不会，验证脚本必须自己 `& 0xFFFFFFFF`——"数值截断"和"移位位数等于宽度"是两个不同维度的问题，前者靠类型、后者靠特判。

**第三处是直连路由的下一跳**。直觉上"直连就不需要下一跳"，但网络接口解析硬件地址时仍需要一个 IP。若把直连的下一跳写成接口地址或空值，分组会出现"路由查到但发不出去"的症状。正确做法是取分组自身的目的地址。这一点在报告里单列，因为它是路由器与主机侧最容易混淆的语义差异。

**第四处是多接口的出口选择**。拓扑里有 7 个接口，若一律用第一个接口，单接口测试完全发现不了，只有在多接口拓扑下才暴露"从错误网口发出"。实现里用命中表项的 `interface_num`，而不是任何固定下标。

**方案对比**：路由表在"vector 线性查找"与"前缀树"之间，我选了前者。线性查找每包 O(N)，N = 9 时可忽略；前缀树查询 O(32)、扩展到大规模路由表更优，但实现复杂、边界多，容易在正确性上引入新风险。指导书也建议先保证正确再谈优化，这与我的取舍一致。掩码方案同理：逐位比较也能实现匹配，但掩码与运算一次比较完 32 位，更贴合指导书，也更容易用脚本独立验证。

**遗留缺陷**：TTL 减为零时，标准行为是回送 ICMP Time Exceeded 报文（`traceroute` 正是靠它工作），本实现只静默丢弃，未实现 ICMP；路由器也未处理分片与 MTU，超过链路 MTU 的分组不做分片、不检查。这两项本课程设计均不要求，测试也不覆盖，属于已知边界。此外线性查找在路由表规模变大时性能会退化，若未来扩展到上千条路由，应换前缀树。

---

## 五、代码附录

### 5.1 router.hh

```cpp
#pragma once

#include <cstdint>
#include <memory>
#include <optional>
#include <vector>

#include "exception.hh"
#include "network_interface.hh"

// \brief A router that has multiple network interfaces and
// performs longest-prefix-match routing between them.
class Router
{
public:
  // Add an interface to the router
  // \param[in] interface an already-constructed network interface
  // \returns The index of the interface after it has been added to the router
  size_t add_interface( std::shared_ptr<NetworkInterface> interface )
  {
    _interfaces.push_back( notnull( "add_interface", std::move( interface ) ) );
    return _interfaces.size() - 1;
  }

  // Access an interface by index
  std::shared_ptr<NetworkInterface> interface( const size_t N ) { return _interfaces.at( N ); }

  // Add a route (a forwarding rule)
  void add_route( uint32_t route_prefix,
                  uint8_t prefix_length,
                  std::optional<Address> next_hop,
                  size_t interface_num );

  // Route packets between the interfaces
  void route();

private:
  // A single forwarding rule in the routing table
  struct Route
  {
    uint32_t prefix;                 // destination network prefix
    uint8_t prefix_length;           // how many high-order bits must match
    std::optional<Address> next_hop; // empty means directly attached
    size_t interface_num;            // outgoing interface index
  };

  // The router's collection of network interfaces
  std::vector<std::shared_ptr<NetworkInterface>> _interfaces {};

  // The routing table: a list of forwarding rules
  std::vector<Route> _routes {};

  // Forward a single datagram: decrement TTL, longest-prefix-match, send it out
  void route_one_datagram( InternetDatagram& dgram );
};
```

### 5.2 router.cc

```cpp
#include "router.hh"

#include <iostream>
#include <limits>

using namespace std;

// route_prefix: The "up-to-32-bit" IPv4 address prefix to match the datagram's destination address against
// prefix_length: For this route to be applicable, how many high-order (most-significant) bits of
//    the route_prefix will need to match the corresponding bits of the datagram's destination address?
// next_hop: The IP address of the next hop. Will be empty if the network is directly attached to the router (in
//    which case, the next hop address should be the datagram's final destination).
// interface_num: The index of the interface to send the datagram out on.
void Router::add_route( const uint32_t route_prefix,
                        const uint8_t prefix_length,
                        const optional<Address> next_hop,
                        const size_t interface_num )
{
  cerr << "DEBUG: adding route " << Address::from_ipv4_numeric( route_prefix ).ip() << "/"
       << static_cast<int>( prefix_length ) << " => " << ( next_hop.has_value() ? next_hop->ip() : "(direct)" )
       << " on interface " << interface_num << "\n";

  _routes.push_back( Route { route_prefix, prefix_length, next_hop, interface_num } );
}

// Go through all the interfaces, and route every incoming datagram to its proper outgoing interface.
void Router::route()
{
  for ( const auto& interface : _interfaces ) {
    auto& received = interface->datagrams_received();
    while ( not received.empty() ) {
      InternetDatagram dgram = received.front();
      received.pop();
      route_one_datagram( dgram );
    }
  }
}

// Decrement the TTL (dropping the datagram if it expires), then forward it via the
// longest-prefix-matching route.
void Router::route_one_datagram( InternetDatagram& dgram )
{
  // ttl <= 1 covers both "already expired" (0) and "expires on this hop" (1);
  // checking before decrementing avoids underflowing 0 to 255.
  if ( dgram.header.ttl <= 1 ) {
    return;
  }
  --dgram.header.ttl;

  // Longest prefix match. A mask of 0 (/0) matches everything; prefix_length 32 is
  // special-cased to avoid shifting a 32-bit value by 32 (undefined behavior).
  const Route* best_route = nullptr;
  int best_length = -1;
  for ( const auto& route : _routes ) {
    uint32_t mask = 0;
    if ( route.prefix_length == 32 ) {
      mask = 0xFFFFFFFFu;
    } else if ( route.prefix_length > 0 ) {
      mask = 0xFFFFFFFFu << ( 32 - route.prefix_length );
    }
    if ( ( dgram.header.dst & mask ) == ( route.prefix & mask )
         && static_cast<int>( route.prefix_length ) > best_length ) {
      best_length = static_cast<int>( route.prefix_length );
      best_route = &route;
    }
  }

  if ( best_route == nullptr ) {
    return;
  }

  // A directly-attached route (no next hop) needs the datagram's own destination as
  // the next hop, so the interface can resolve its hardware address via ARP.
  const Address next_hop
    = best_route->next_hop.has_value() ? *best_route->next_hop : Address::from_ipv4_numeric( dgram.header.dst );

  // The TTL changed, so the header checksum must be recomputed before transmission.
  dgram.header.compute_checksum();

  _interfaces[best_route->interface_num]->send_datagram( dgram, next_hop );
}
```

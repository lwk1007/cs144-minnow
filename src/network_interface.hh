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

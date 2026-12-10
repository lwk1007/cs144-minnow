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

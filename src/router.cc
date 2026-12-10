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
  const Address next_hop = best_route->next_hop.has_value() ? *best_route->next_hop
                                                            : Address::from_ipv4_numeric( dgram.header.dst );

  // The TTL changed, so the header checksum must be recomputed before transmission.
  dgram.header.compute_checksum();

  _interfaces[best_route->interface_num]->send_datagram( dgram, next_hop );
}

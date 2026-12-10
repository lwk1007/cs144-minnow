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

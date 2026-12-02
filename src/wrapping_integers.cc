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

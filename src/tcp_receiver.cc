#include "tcp_receiver.hh"
#include <algorithm>

using namespace std;
void TCPReceiver::receive( TCPSenderMessage msg )
{
  // A. RST优先
  if ( msg.RST ) {
    reader().set_error();
    return;
  }
  // B. 还没有ISN（未连接）
  if ( !isn_.has_value() ) {
    if ( !msg.SYN ) {
      return; // 没有SYN，直接丢掉
    }
    // 收到SYN，设置ISN
    isn_ = msg.seqno;
  }
  // C. 已经有ISN，开始解序号
  uint64_t checkpoint = 1 + writer().bytes_pushed();
  uint64_t abs_seqno = msg.SYN ? 1 : msg.seqno.unwrap( *isn_, checkpoint );
  uint64_t stream_index = abs_seqno - 1;
  // D. 交给重组器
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

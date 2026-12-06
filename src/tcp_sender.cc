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

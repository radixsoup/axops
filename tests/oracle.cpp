// Test adapter. Links only the pinned openarm_can pure codec and motor classes.
#include <iomanip>
#include <iostream>
#include <vector>

#include <openarm/damiao_motor/dm_motor.hpp>
#include <openarm/damiao_motor/dm_motor_control.hpp>

namespace dm = openarm::damiao_motor;

int main() {
    std::cout << std::setprecision(17);
    for (unsigned model = 0; model < static_cast<unsigned>(dm::MotorType::COUNT); ++model) {
        auto type = static_cast<dm::MotorType>(model);
        dm::Motor motor(type, 1, 17);
        auto limits = dm::Motor::get_limit_param(type);
        for (unsigned code = 0; code < 16; ++code) {
            for (unsigned v : {0u, 1u, 383u, 2048u, 4094u, 4095u}) {
                for (unsigned q : {0u, 1u, 0x1234u, 32768u, 65535u}) {
                    unsigned torque = 4095 - v;
                    std::vector<uint8_t> bytes{
                        static_cast<uint8_t>(code << 4 | 1),
                        static_cast<uint8_t>(q >> 8), static_cast<uint8_t>(q),
                        static_cast<uint8_t>(v >> 4),
                        static_cast<uint8_t>((v & 15u) << 4 | torque >> 8),
                        static_cast<uint8_t>(torque), 37, 46
                    };
                    auto state = dm::CanPacketDecoder::parse_motor_state_data(motor, bytes);
                    std::cout << "S " << model << " " << code << " " << q << " " << v << " "
                              << torque << " " << state.position << " " << state.velocity << " "
                              << state.torque << " " << state.t_mos << " " << state.t_rotor << " "
                              << static_cast<unsigned>(state.error_code) << " "
                              << dm::motor_error_to_string(state.error_code) << "\n";
                }
            }
        }
        for (double f : {-1.0, -0.73, -0.125, 0.0, 0.12, 0.82, 1.0}) {
            dm::MITParam command{
                500 * (f + 1) / 2, 5 * (1 - f) / 2,
                limits.pMax * f, limits.vMax * -f, limits.tMax * f
            };
            auto packet = dm::CanPacketEncoder::create_mit_control_command(motor, command);
            std::cout << "M " << model << " " << packet.send_can_id;
            for (auto byte : packet.data)
                std::cout << " " << static_cast<unsigned>(byte);
            std::cout << " " << command.q << " " << command.dq << " " << command.tau << " "
                      << command.kp << " " << command.kd << " "
                      << limits.pMax << " " << limits.vMax << " " << limits.tMax << "\n";
        }
    }
}
